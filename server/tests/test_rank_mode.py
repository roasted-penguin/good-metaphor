"""서버 순위 방식(T-183): RANK_MODE=score(점수로 다시 매김), QUERY_MODE=sentence(문장 자체로 검색), 설정 검증."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import rescore
from app.config import Settings, load_common_graph
from app.retriever import LazyLightRAGRetriever, LightRAGRetriever, Rescorer, RetrieverError, context_nodes
from fakes import FakeLLM, FakeRetriever

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMON_GRAPH = REPO_ROOT / "extension" / "data" / "common" / "maplestory.json"
GRAPH = load_common_graph(COMMON_GRAPH)
TOKEN = {"X-Install-Token": "install-a"}


def _settings(**kw):
    base = dict(gemini_api_key=None, workspace="common_maplestory", workspace_version="v1",
                rate_limit_per_min=30, common_graph_path=str(COMMON_GRAPH))
    base.update(kw)
    return Settings(**base)


def _context(names):
    lines = "\n".join(json.dumps({"entity": n}, ensure_ascii=False) for n in names)
    return f"Knowledge Graph Data (Entity):\n\n```json\n{lines}\n```\n"


class FakeRag:
    def __init__(self, names):
        self.names = names
        self.params = []

    async def aquery(self, sentence, param):
        self.params.append(param)
        return _context(self.names)


def _embed_by_rule(graph):
    """노드 글에 'TARGET' 노드 라벨이 있으면 문장과 같은 방향, 아니면 다른 방향. 호출 기록을 남긴다."""
    calls = []
    target = {n["label"] for n in graph["nodes"] if n["id"] == "cube"}

    async def embed(texts):
        calls.append(list(texts))
        out = []
        for t in texts:
            if t.startswith("Q:") or any(lbl in t for lbl in target):
                out.append([1.0, 0.0, 0.0])
            else:
                out.append([0.0, 1.0, 0.0])
        return np.asarray(out)

    return embed, calls


def test_score_모드는_맥락_순서가_아니라_점수로_고른다():
    names = [n["label"] for n in GRAPH["nodes"] if n["id"] in ("starforce", "meso", "cube")]
    rag = FakeRag(names)
    embed, calls = _embed_by_rule(GRAPH)
    r = LightRAGRetriever(rag, GRAPH, rescorer=Rescorer(GRAPH, {"directWeight": 1, "tagWeight": 0}, embed),
                          pool_k=77)
    out = asyncio.run(r.candidates("Q: 아무 문장", ["확률형 강화"], ["강화"], top_k=3))
    assert out[0].id == "cube"
    assert {c.id for c in out} == {"starforce", "meso", "cube"}  # 맥락 밖 노드는 들어오지 않는다
    assert out[0].direct == pytest.approx(1.0)
    assert rag.params[0].top_k == 77  # 넓게 받는다
    # 그래프 글은 한 글씩, 질의도 한 글씩(ADR 0011)
    assert all(len(c) == 1 for c in calls)


def test_score_모드_그래프_벡터는_한_번만_만든다():
    embed, calls = _embed_by_rule(GRAPH)
    rs = Rescorer(GRAPH, {}, embed)
    asyncio.run(rs.rank("Q: 하나", None))
    n = len(calls)
    asyncio.run(rs.rank("Q: 둘", None))
    assert len(calls) == n + 1
    assert n == len(rescore.embed_items(GRAPH, {})) + 1


def test_pool_graph면_LightRAG를_부르지_않고_그래프_전체를_매긴다():
    rag = FakeRag([])
    embed, _ = _embed_by_rule(GRAPH)
    r = LightRAGRetriever(rag, GRAPH, rescorer=Rescorer(GRAPH, {"directWeight": 1, "tagWeight": 0}, embed), pool="graph")
    out = asyncio.run(r.candidates("Q: 문장", [], [], top_k=3))
    assert out[0].id == "cube" and not rag.params


def test_context_모드는_예전_그대로():
    names = [n["label"] for n in GRAPH["nodes"] if n["id"] in ("starforce", "meso")]
    rag = FakeRag(names)
    out = asyncio.run(LightRAGRetriever(rag, GRAPH).candidates("문장", [], ["강화"], top_k=3))
    assert [c.id for c in out] == [n["id"] for n in context_nodes(_context(names), GRAPH)]
    assert out[0].score == 1.0 and rag.params[0].top_k == 40


def test_score_모드_별칭_가산은_원문으로():
    """같은 벡터면 별칭(은어)이 문장에 있는 노드가 앞선다(admin aliasBoost)."""
    star = next(n for n in GRAPH["nodes"] if n["id"] == "starforce")
    alias = star["aliases"][0]

    async def flat(texts):
        return np.asarray([[1.0, 0.0] for _ in texts])

    retrieval = rescore.load_retrieval(REPO_ROOT / "extension" / "config" / "admin.json")
    out = asyncio.run(Rescorer(GRAPH, retrieval, flat).rank(f"{alias} 했다", None, top_k=1))
    assert out[0].id == "starforce"


def test_임베딩_실패는_RetrieverError():
    async def boom(texts):
        raise ConnectionError("ollama down")

    r = LightRAGRetriever(FakeRag([]), GRAPH, rescorer=Rescorer(GRAPH, {}, boom), pool="graph")
    with pytest.raises(RetrieverError):
        asyncio.run(r.candidates("문장", [], [], top_k=3))


def test_lazy_retriever는_score면_rescorer를_붙인다(monkeypatch, tmp_path):
    from app import rag as rag_mod

    s = _settings(rank_mode="score", rescore_embedder="index", rescore_pool_k=55, lightrag_working_dir=str(tmp_path))
    monkeypatch.setattr(rag_mod, "index_status", lambda _s: (True, None))

    async def fake_open(_s):
        return FakeRag([])

    monkeypatch.setattr(rag_mod, "open_rag", fake_open)
    lazy = LazyLightRAGRetriever(s, GRAPH)
    inner = asyncio.run(lazy._ensure())
    assert inner._rescorer is not None and inner._pool_k == 55 and inner._pool == "graph"  # 기본 모음(T-241)
    s2 = _settings(rank_mode="context", lightrag_working_dir=str(tmp_path))
    assert asyncio.run(LazyLightRAGRetriever(s2, GRAPH)._ensure())._rescorer is None


# ---- QUERY_MODE ----

def _client(settings):
    from app.main import create_app

    llm = FakeLLM()
    retriever = FakeRetriever(GRAPH)
    app = create_app(deps={"settings": settings, "llm": llm, "retriever": retriever})
    return TestClient(app), llm


def test_sentence_모드는_키워드_LLM을_부르지_않고_문장으로_찾는다():
    client, llm = _client(_settings(query_mode="sentence", rank_mode="score"))
    r = client.post("/v1/analogy", json={"sentence": "스타포스 강화 확률"}, headers=TOKEN)
    assert r.status_code == 200
    d = r.json()["debug"]
    assert llm.count("keyword") == 0 and llm.count("analogy") == 1
    assert d["keywords"] == {"hl": ["스타포스 강화 확률"], "ll": ["스타포스 강화 확률"]}
    assert d["rank"] == {"mode": "score", "query": "sentence"}


def test_기본은_점수_순위와_문장_질의_되돌리면_키워드와_맥락_순서():
    assert (Settings.from_env({}).rank_mode, Settings.from_env({}).query_mode) == ("score", "sentence")
    client, llm = _client(_settings(rank_mode="context", query_mode="keywords"))
    r = client.post("/v1/analogy", json={"sentence": "스타포스 강화 확률"}, headers=TOKEN)
    assert r.json()["debug"]["rank"] == {"mode": "context", "query": "keywords"}
    assert llm.count("keyword") == 1


# ---- 설정 ----

def test_환경변수로_순위_방식을_읽는다():
    s = Settings.from_env({"RANK_MODE": "Score", "QUERY_MODE": "sentence", "RESCORE_POOL": "graph",
                           "RESCORE_POOL_K": "120", "ADMIN_CONFIG_PATH": "/x/admin.json"})
    assert (s.rank_mode, s.query_mode, s.rescore_pool, s.rescore_pool_k, s.admin_config_path) == \
        ("score", "sentence", "graph", 120, "/x/admin.json")


@pytest.mark.parametrize("key", ["RANK_MODE", "QUERY_MODE", "RESCORE_POOL"])
def test_모르는_값은_거절한다(key):
    with pytest.raises(ValueError):
        Settings.from_env({key: "nope"})
