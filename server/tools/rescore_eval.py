"""서버 점수 순위를 HTTP·비유 LLM 없이 평가셋으로 잰다(T-241).

서버와 같은 함수(make_rescorer → Rescorer.rank, 후보 모음은 LightRAGRetriever)를 부르고, 평가 도구(tools/eval.mjs)의
scoreCases와 같은 규칙으로 센다(음성 문장은 따로, 기대 노드가 없는 문장은 빼고).

    cd server
    RESCORE_EMBEDDER=e5 .venv/bin/python -m tools.rescore_eval                   # 그래프 전체(LightRAG 안 씀)
    RESCORE_EMBEDDER=index EMBEDDING_PROVIDER=ollama .venv/bin/python -m tools.rescore_eval --lightrag   # 시드 인덱스의 LightRAG 후보 모음
        [--out 결과.json] [--compare 기준.json]   # 문장별 1위 저장 / 기준에서 1위로 맞히던 문장이 틀리면 회귀로 찍는다
        [--weights 0.3,0.7]                       # directWeight,tagWeight 덮어쓰기(비교용)

--lightrag는 질의 문장으로 LightRAG를 부르므로(QUERY_MODE=sentence와 같다) 인덱스 임베딩(맥 Ollama 등)이 있어야 한다.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from app import rescore
from app.config import Settings, load_common_graph
from app.retriever import LightRAGRetriever, make_rescorer

REPO_ROOT = Path(__file__).resolve().parents[2]
SETS = (("평가셋", "eval-set.json"), ("검증", "eval-holdout.json"), ("홀드아웃", "eval-unseen.json"))


def score_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """eval-lib.mjs scoreCases와 같은 셈. rows: {sentence, expect, forbid, top}."""
    n = h1 = h3 = neg = neg_pass = 0
    for r in rows:
        top = r["top"]
        if r["forbid"]:
            neg += 1
            neg_pass += (top[0] if top else None) not in r["forbid"]
            continue
        if not r["expect"]:
            continue
        n += 1
        h1 += bool(top) and top[0] in r["expect"]
        h3 += any(x in r["expect"] for x in top[:3])
    return {"n": n, "hit1": h1, "hit3": h3, "neg": neg, "negPass": neg_pass}


def regressions(base: dict[str, list[dict[str, Any]]], now: dict[str, list[dict[str, Any]]]) -> list[tuple[str, str, str, str]]:
    """기준에서 1위로 맞히던 문장이 지금 틀린 것: (셋, 문장, 기준 1위, 지금 1위)."""
    out = []
    for name, rows in base.items():
        cur = {r["sentence"]: r for r in now.get(name, [])}
        for r in rows:
            c = cur.get(r["sentence"])
            if not c or not r["expect"] or r["forbid"]:
                continue
            if r["top"] and r["top"][0] in r["expect"] and not (c["top"] and c["top"][0] in c["expect"]):
                out.append((name, r["sentence"], r["top"][0], c["top"][0] if c["top"] else "-"))
    return out


async def run(settings: Settings, use_lightrag: bool, weights: str | None) -> dict[str, list[dict[str, Any]]]:
    graph = load_common_graph(settings.common_graph_path, settings.tags_path)
    rag = None

    def index_embed():
        from app import rag as rag_mod

        return rag_mod.make_embedding_func(settings)

    rescorer = make_rescorer(settings, graph, index_embed)
    if weights:
        dw, tw = (float(x) for x in weights.split(","))
        rescorer._retrieval = {**rescorer._retrieval, "directWeight": dw, "tagWeight": tw}
    if use_lightrag:
        from app import rag as rag_mod

        ready, reason = rag_mod.index_status(settings)
        if not ready:
            sys.exit(f"인덱스 준비 안 됨: {reason}")
        rag = await rag_mod.open_rag(settings)
    retriever = LightRAGRetriever(rag, graph, rescorer=rescorer, pool="lightrag" if use_lightrag else "graph",
                                  pool_k=settings.rescore_pool_k)
    out: dict[str, list[dict[str, Any]]] = {}
    try:
        for name, file in SETS:
            cases = json.loads((REPO_ROOT / "tools" / file).read_text(encoding="utf-8"))
            rows = []
            for c in cases:
                s = c["sentence"]
                cands = await retriever.candidates(s, [s], [s], top_k=3)
                rows.append({"sentence": s, "expect": c.get("expectNodes", []), "forbid": c.get("forbidNodes", []),
                             "top": [x.id for x in cands], "scores": [x.score for x in cands]})
            out[name] = rows
    finally:
        await rescorer.close()
        if rag is not None:
            await rag.finalize_storages()
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lightrag", action="store_true", help="LightRAG 후보 모음으로(인덱스 필요)")
    ap.add_argument("--out", help="문장별 결과 JSON")
    ap.add_argument("--compare", help="기준 결과 JSON(회귀 확인)")
    ap.add_argument("--weights", help="directWeight,tagWeight")
    a = ap.parse_args()
    s = Settings.from_env()
    res = asyncio.run(run(s, a.lightrag, a.weights))
    who = f"{s.rescore_embedder}" + (f"({s.embedding_provider}:{s.embedding_model})" if s.rescore_embedder == "index" else "")
    print(f"임베더 {who} · 후보 모음 {'LightRAG' if a.lightrag else '그래프 전체'}" + (f" · 가중치 {a.weights}" if a.weights else ""))
    for name, rows in res.items():
        r = score_rows(rows)
        neg = f" · 음성 {r['negPass']}/{r['neg']}" if r["neg"] else ""
        print(f"  {name}: hit@1 {r['hit1']}/{r['n']} · hit@3 {r['hit3']}/{r['n']}{neg}")
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.compare:
        base = json.loads(Path(a.compare).read_text(encoding="utf-8"))
        regs = regressions(base, res)
        print(f"회귀 {len(regs)}건 (기준 {a.compare})")
        for name, sent, was, now in regs:
            print(f"  [{name}] {sent[:40]}… {was} → {now}")


if __name__ == "__main__":
    main()
