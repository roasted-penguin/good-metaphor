"""서버 점수 순위(T-183): 브라우저 extension/lib/retrieval.js retrieve()와 같은 점수식을 파이썬으로.

점수 = 직접 유사도 × directWeight + 최고 태그 유사도(− 감점) × tagWeight + 별칭 가산.
- 태그 유사도는 'tag:<id>' 벡터와 예문 벡터('tag:<id>#<n>', tagVectorMode 'max') 중 최대(tagSimilarity).
- 감점은 retrievalFor: admin.retrieval.tagPenalty 위에 관심사 그래프 tagPenalty를 태그별로 덮어쓴다.
- 별칭 가산은 aliasMatch(강한 별칭) 또는 약한 별칭 + 메이플 단서(mapleCue: 강한 별칭이나 cueWords, T-149·T-152·T-199).
- 임베딩 글(nodeText·tagText)은 extension/lib/graph.js embedItems와 같다.
서버에 없는 것: 피드백 가감·오버레이 boosts·판정기(tagJudge). 서버는 공통 그래프만 다루고(규칙 3) 피드백은 확장에만 있다.
이 모듈은 순수 함수만 둔다(네트워크·LightRAG 없음). 같은 입력에서 retrieval.js와 같은 순위가 나오는지는
server/tests/fixtures/rescore_parity.json(확장 쪽 tests/unit/rescore-parity.test.mjs가 만든다)으로 확인한다.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

log = logging.getLogger(__name__)

# retrieve() 기본값과 같다. admin.json을 못 읽을 때만 쓴다(별칭 가산 0, 감점 없음)
DEFAULT_RETRIEVAL: dict[str, Any] = {"directWeight": 0.45, "tagWeight": 0.55, "tagAgg": "max",
                                     "tagPenalty": {}, "aliasBoost": 0.0}

# \p{Script=Hangul}의 범위(유니코드 Scripts.txt). 파이썬 re는 \p를 몰라 직접 적는다
_HANGUL = ("ᄀ-ᇿ〮-〯ㄱ-ㆎ㈀-㈞㉠-㉾ꥠ-ꥼ"
           "가-힣ힰ-ퟆퟋ-ퟻﾠ-ﾾￂ-ￇￊ-ￏￒ-ￗￚ-ￜ")
# retrieval.js CUE_PARTICLES·CUE_VERB_STEMS와 같은 순서(긴 것 먼저)
CUE_PARTICLES = ["이랑", "까지", "부터", "에서", "으로", "처럼", "보다", "하고",
                 "랑", "은", "는", "이", "가", "을", "를", "의", "에", "로", "와", "과", "도", "만"]
CUE_VERB_STEMS = ["하", "해", "했", "한", "할"]
_CUE_TAIL = re.compile(f"(?:(?:{'|'.join(CUE_PARTICLES)}){{0,2}}(?![{_HANGUL}])|(?:{'|'.join(CUE_VERB_STEMS)}))")


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    return dot / math.sqrt(na * nb) if na and nb else 0.0


def _boundary_before(t: str, i: int) -> bool:
    """retrieval.js의 앞 경계 (?:^|[\\s\\p{P}\\p{S}])."""
    if i == 0:
        return True
    c = t[i - 1]
    return c.isspace() or unicodedata.category(c)[0] in ("P", "S")


def _starts(t: str, word: str) -> Iterable[int]:
    i = t.find(word)
    while i != -1:
        yield i
        i = t.find(word, i + 1)


def alias_match(text: str | None, aliases: Iterable[Any] | None) -> bool:
    """aliasMatch: 둘 다 NFKC, 별칭 앞이 경계면 맞다(뒤는 무엇이든, 조사가 붙는다)."""
    if not text or not aliases:
        return False
    t = unicodedata.normalize("NFKC", text)
    for a in aliases:
        al = unicodedata.normalize("NFKC", str(a or "")).strip()
        if al and any(_boundary_before(t, i) for i in _starts(t, al)):
            return True
    return False


def cue_word_match(text: str | None, words: Iterable[Any] | None) -> bool:
    """cueWordMatch: 앞 경계 + 뒤는 한글 아님 / 조사 1~2개 뒤 한글 아님 / 동사 어간."""
    if not text or not words:
        return False
    t = unicodedata.normalize("NFKC", text)
    for w in words:
        cw = unicodedata.normalize("NFKC", str(w or "")).strip()
        if not cw:
            continue
        for i in _starts(t, cw):
            if _boundary_before(t, i) and _CUE_TAIL.match(t, i + len(cw)):
                return True
    return False


def maple_cue(text: str | None, graph: Mapping[str, Any]) -> bool:
    if not text:
        return False
    if any(alias_match(text, n.get("aliases")) for n in graph.get("nodes", [])):
        return True
    cue = graph.get("cueWords")
    return cue_word_match(text, cue if isinstance(cue, list) else [])


def retrieval_for(retrieval: Mapping[str, Any] | None, graph: Mapping[str, Any]) -> dict[str, Any]:
    """retrievalFor: 그래프 tagPenalty가 admin 값을 태그별로 덮어쓴다. 입력은 바꾸지 않는다."""
    r = dict(retrieval or {})
    r["tagPenalty"] = {**(r.get("tagPenalty") or {}), **(graph.get("tagPenalty") or {})}
    return r


def tag_desc_text(t: Mapping[str, Any]) -> str:
    return f"{t.get('label')}: {t.get('desc') or ''}".strip()


def tag_text(t: Mapping[str, Any]) -> str:
    return " ".join([tag_desc_text(t), *(t.get("examples") or [])])


def node_text(n: Mapping[str, Any], tag_map: Mapping[str, Mapping[str, Any]], mode: str = "full") -> str:
    tt = tag_desc_text if mode == "desc" else tag_text
    structure = " ".join(tt(tag_map[i]) for i in n.get("tags", []) if i in tag_map)
    return f"{structure} {n['label']}. {' '.join(n.get('facts', []))}".strip()


def embed_items(graph: Mapping[str, Any], retrieval: Mapping[str, Any] | None = None) -> list[tuple[str, str]]:
    """embedItems와 같은 (키, 글) 목록. nodeTextMode 'full'|'desc', tagVectorMode 'joined'|'max'."""
    r = retrieval or {}
    tags = graph.get("tags", [])
    tag_map = {t["id"]: t for t in tags}
    out: list[tuple[str, str]] = []
    if r.get("tagVectorMode") == "max":
        for t in tags:
            out.append(("tag:" + t["id"], tag_desc_text(t)))
            out.extend((f"tag:{t['id']}#{i + 1}", e) for i, e in enumerate(t.get("examples") or []))
    else:
        out.extend(("tag:" + t["id"], tag_text(t)) for t in tags)
    mode = "desc" if r.get("nodeTextMode") == "desc" else "full"
    out.extend(("node:" + n["id"], node_text(n, tag_map, mode)) for n in graph.get("nodes", []))
    return out


def tag_similarity(q: Sequence[float], tag_id: str, vecs: Mapping[str, Sequence[float]]) -> float | None:
    v = vecs.get("tag:" + tag_id)
    best = cosine(q, v) if v is not None else None
    i = 1
    while (e := vecs.get(f"tag:{tag_id}#{i}")) is not None:
        s = cosine(q, e)
        if best is None or s > best:
            best = s
        i += 1
    return best


def score_nodes(q: Sequence[float], graph: Mapping[str, Any], vecs: Mapping[str, Sequence[float]],
                retrieval: Mapping[str, Any] | None = None, alias_text: str = "",
                pool: Iterable[str] | None = None, top_k: int = 3) -> list[dict[str, Any]]:
    """retrieve()의 점수·정렬. pool(노드 id 모음)이 있으면 그 노드만 매긴다(그래프 순서 유지, 동점은 그래프 순서).

    반환 항목: {node, score, direct, tagId, tagSim}. retrieval은 retrieval_for를 거친 값을 넘긴다.
    """
    r = {**DEFAULT_RETRIEVAL, **(retrieval or {})}
    dw, tw = float(r["directWeight"]), float(r["tagWeight"])
    penalty = r.get("tagPenalty") or {}
    alias_boost = float(r.get("aliasBoost") or 0)
    take = 2 if r.get("tagAgg") == "top2mean" else 1
    pool_set = set(pool) if pool is not None else None

    tag_sim: dict[str, float] = {}
    for t in graph.get("tags", []):
        s = tag_similarity(q, t["id"], vecs)
        if s is not None:
            tag_sim[t["id"]] = s

    cue: list[bool] = []  # 약한 별칭이 맞은 노드가 있을 때만 한 번 계산

    def cue_ok() -> bool:
        if not cue:
            cue.append(maple_cue(alias_text, graph))
        return cue[0]

    scored = []
    for n in graph.get("nodes", []):
        if pool_set is not None and n["id"] not in pool_set:
            continue
        v = vecs.get("node:" + n["id"])
        direct = cosine(q, v) if v is not None else 0.0
        ranked = sorted(({"id": i, "sim": tag_sim.get(i, 0.0), "adj": tag_sim.get(i, 0.0) - (penalty.get(i) or 0)}
                         for i in n.get("tags", [])), key=lambda x: -x["adj"])
        top = ranked[:take]
        tag_score = max(0.0, sum(x["adj"] for x in top) / len(top)) if top else 0.0
        best = ranked[0]["id"] if ranked and ranked[0]["sim"] > 0 else None
        alias = alias_boost if alias_boost and (
            alias_match(alias_text, n.get("aliases")) or (alias_match(alias_text, n.get("weakAliases")) and cue_ok())
        ) else 0.0
        scored.append({"node": n, "score": dw * direct + tw * tag_score + alias, "direct": direct,
                       "tagId": best, "tagSim": ranked[0]["sim"] if best else 0.0})
    scored.sort(key=lambda x: -x["score"])  # 안정 정렬: 동점은 그래프 순서(JS sort와 같다)
    return scored[:top_k]


def load_retrieval(path: str | os.PathLike | None) -> dict[str, Any]:
    """admin.json의 retrieval(확장과 같은 값). 못 읽으면 경고하고 DEFAULT_RETRIEVAL."""
    if path:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            r = data.get("retrieval") if isinstance(data, dict) else None
            if isinstance(r, dict):
                return {k: v for k, v in r.items() if not k.startswith("_")}
            log.warning("admin.json에 retrieval이 없어 기본 점수 설정을 써요: %s", path)
        except (OSError, ValueError) as e:
            log.warning("admin.json을 읽지 못해 기본 점수 설정을 써요: %s (%s)", path, type(e).__name__)
    return dict(DEFAULT_RETRIEVAL)
