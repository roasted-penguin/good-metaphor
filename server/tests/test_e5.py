"""점수 순위 e5 임베딩(T-241): 미리 계산 벡터, 접두어, 보조 프로세스, 설정."""
from __future__ import annotations

import asyncio
import base64
import json
import shutil
import struct
import sys
from pathlib import Path

import pytest

from app import e5, rescore
from app.config import Settings, load_common_graph
from app.main import rank_embedder_id
from app.retriever import Rescorer, make_rescorer

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMON_GRAPH = REPO_ROOT / "extension" / "data" / "common" / "maplestory.json"
ADMIN = REPO_ROOT / "extension" / "config" / "admin.json"
VECTORS = REPO_ROOT / "extension" / "data" / "vectors" / "maplestory.json"
GRAPH = load_common_graph(COMMON_GRAPH)
FAKE = Path(__file__).with_name("fake_e5_sidecar.py")


def _b64(vec):
    return base64.b64encode(struct.pack(f"<{len(vec)}f", *vec)).decode()


def _vector_file(tmp_path, entries, embedder_id=e5.E5_EMBEDDER_ID, prefix="passage: ", dim=2):
    f = {"format": 1, "interest": "maplestory", "embedderId": embedder_id, "passagePrefix": prefix,
         "encoding": "f32le-base64", "dim": dim, "count": len(entries),
         "vectors": {e5.text_hash(t): _b64(v) for t, v in entries}}
    p = tmp_path / "v.json"
    p.write_text(json.dumps(f), encoding="utf-8")
    return p


def _settings(**kw):
    base = dict(gemini_api_key=None, workspace="common_maplestory", workspace_version="v1",
                rate_limit_per_min=30, common_graph_path=str(COMMON_GRAPH), admin_config_path=str(ADMIN))
    base.update(kw)
    return Settings(**base)


# ---- 미리 계산 벡터 ----

def test_벡터_해독은_f32_리틀엔디언이고_길이가_다르면_None():
    assert e5.decode_vector(_b64([0.5, -1.25]), 2) == [0.5, -1.25]
    assert e5.decode_vector(_b64([0.5]), 2) is None
    assert e5.decode_vector("@@", 2) is None
    assert e5.decode_vector(None, 2) is None


def test_미리_계산_벡터는_임베더와_접두어가_같을_때만(tmp_path):
    p = _vector_file(tmp_path, [("글", [1.0, 0.0])])
    assert e5.load_precomputed(p, e5.E5_EMBEDDER_ID, "passage: ") == {e5.text_hash("글"): [1.0, 0.0]}
    assert e5.load_precomputed(p, "other@q8", "passage: ") == {}
    assert e5.load_precomputed(p, e5.E5_EMBEDDER_ID, "") == {}
    assert e5.load_precomputed(tmp_path / "없음.json", e5.E5_EMBEDDER_ID, "passage: ") == {}
    assert e5.load_precomputed(None, e5.E5_EMBEDDER_ID, "passage: ") == {}


def test_저장소의_미리_계산_벡터로_노드_글을_모두_덮는다():
    """확장 build:vectors 파일 키(sha1(글))와 서버 embed_items 글이 같아야 노드 글을 다시 임베딩하지 않는다."""
    _, _, pp = e5.e5_prefixes(ADMIN)
    pre = e5.load_precomputed(VECTORS, e5.E5_EMBEDDER_ID, pp)
    retrieval = rescore.retrieval_for(rescore.load_retrieval(ADMIN), GRAPH)
    node_texts = [t for k, t in rescore.embed_items(GRAPH, retrieval) if k.startswith("node:")]
    assert node_texts and all(e5.text_hash(t) in pre for t in node_texts)
    assert all(len(v) == 768 for v in pre.values())


def test_admin_모델이_e5가_아니면_거절한다(tmp_path):
    p = tmp_path / "admin.json"
    p.write_text(json.dumps({"embedding": {"model": "x/other", "dtype": "q8"}}), encoding="utf-8")
    with pytest.raises(ValueError):
        e5.e5_prefixes(p)
    assert e5.e5_prefixes(ADMIN) == (e5.E5_EMBEDDER_ID, "query: ", "passage: ")


# ---- Rescorer 접두어·미리 계산 ----

def test_질의는_query_접두어_없는_그래프_글만_passage_접두어로_임베딩한다():
    retrieval = rescore.retrieval_for({}, GRAPH)
    items = rescore.embed_items(GRAPH, retrieval)
    pre = {e5.text_hash(t): [0.0, 1.0] for k, t in items if k != "node:cube"}
    calls = []

    async def embed(texts):
        calls.extend(texts)
        return [[1.0, 0.0] for _ in texts]

    rs = Rescorer(GRAPH, {"directWeight": 1, "tagWeight": 0}, embed, query_prefix="query: ",
                  passage_prefix="passage: ", precomputed=pre)
    out = asyncio.run(rs.rank("문장", None, top_k=1))
    cube_text = dict(items)["node:cube"]
    assert calls == ["passage: " + cube_text, "query: 문장"]
    assert rs.embedded_graph_texts == 1
    assert out[0].id == "cube"  # 미리 계산 벡터 [0,1]과 질의 [1,0]은 직교, cube만 같은 방향


# ---- 보조 프로세스(가짜) ----

def _model_dir(tmp_path):
    (tmp_path / "onnx").mkdir()
    (tmp_path / "onnx" / "model_quantized.onnx").write_bytes(b"")
    return str(tmp_path)


def _fake(tmp_path):
    return e5.E5Sidecar(_model_dir(tmp_path), node=sys.executable, script=FAKE)


def test_보조_프로세스는_한_글씩_벡터를_돌려준다(tmp_path):
    side = _fake(tmp_path)

    async def go():
        try:
            return await side.embed(["ab", "abcd"])
        finally:
            await side.close()

    out = asyncio.run(go())
    assert [v[0] for v in out] == [2.0, 4.0]


def test_보조_프로세스가_죽으면_오류를_내고_다음_요청에_다시_띄운다(tmp_path):
    side = _fake(tmp_path)

    async def go():
        a = await side.embed(["x"])
        with pytest.raises(e5.E5Unavailable):
            await side.embed(["!crash"])
        b = await side.embed(["x"])
        await side.close()
        return a[0][2], b[0][2]

    pid_a, pid_b = asyncio.run(go())
    assert pid_a != pid_b


def test_오류_줄은_E5Unavailable(tmp_path):
    side = _fake(tmp_path)

    async def go():
        try:
            with pytest.raises(e5.E5Unavailable):
                await side.embed(["!error"])
            return await side.embed(["ok"])  # 같은 프로세스로 계속
        finally:
            await side.close()

    assert asyncio.run(go())[0][0] == 2.0


def test_준비_안_되면_E5Unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_E5_NOT_READY", "1")
    with pytest.raises(e5.E5Unavailable):
        asyncio.run(_fake(tmp_path).embed(["x"]))


def test_모델_파일이_없으면_띄우지_않는다(tmp_path):
    side = e5.E5Sidecar(str(tmp_path), node=sys.executable, script=FAKE)
    with pytest.raises(e5.E5Unavailable, match="E5_MODEL_DIR"):
        asyncio.run(side.embed(["x"]))


# ---- 설정·조립 ----

def test_환경변수로_e5를_고르고_벡터_경로는_그래프_폴더_옆():
    s = Settings.from_env({"RESCORE_EMBEDDER": "E5", "E5_MODEL_DIR": "/m", "E5_NODE": "/usr/bin/node",
                           "COMMON_GRAPH_PATH": "/data/common/maplestory.json"})
    assert (s.rescore_embedder, s.e5_model_dir, s.e5_node) == ("e5", "/m", "/usr/bin/node")
    assert s.vectors_path == "/data/vectors/maplestory.json"
    assert Settings.from_env({"VECTORS_PATH": "/v.json"}).vectors_path == "/v.json"
    with pytest.raises(ValueError):
        Settings.from_env({"RESCORE_EMBEDDER": "nope"})


def test_기본은_e5와_그래프_전체():
    # 2026-12-12 판정(T-241). 되돌림은 RESCORE_EMBEDDER=index RESCORE_POOL=lightrag
    s = Settings.from_env({})
    assert (s.rescore_embedder, s.rescore_pool) == ("e5", "graph")


def test_e5_준비_이유(tmp_path):
    (tmp_path / "m").mkdir()
    model = _model_dir(tmp_path / "m")
    ready = tmp_path / "ok" / "e5" / "embed.mjs"  # 위 폴더에 node_modules/onnxruntime-web이 있는 배치
    ready.parent.mkdir(parents=True)
    (tmp_path / "ok" / "node_modules" / "onnxruntime-web").mkdir(parents=True)
    assert e5.missing_reason(model, node=sys.executable, script=ready) is None
    assert "E5_NODE" in e5.missing_reason(model, node=str(tmp_path / "없는-node"), script=ready)
    assert "E5_MODEL_DIR" in e5.missing_reason(str(tmp_path / "없음"), node=sys.executable, script=ready)
    lonely = tmp_path / "x" / "embed.mjs"
    lonely.parent.mkdir()
    assert "node_modules" in e5.missing_reason(model, node=sys.executable, script=lonely)


def test_기본_e5인데_준비가_안_되면_503이고_index로_몰래_바꾸지_않는다(tmp_path, monkeypatch):
    """노드·모델이 없는 곳(CI server 잡 등): 검색은 503 + 할 일, LightRAG는 열지 않는다."""
    from fastapi.testclient import TestClient

    from app import rag as rag_mod
    from app.main import create_app
    from app.retriever import LazyLightRAGRetriever
    from fakes import FakeLLM

    s = _settings(e5_model_dir=str(tmp_path / "없음"), lightrag_working_dir=str(tmp_path), query_mode="sentence")
    assert (s.rescore_embedder, s.rank_mode) == ("e5", "score")
    monkeypatch.setattr(rag_mod, "index_status", lambda _s: (True, None))
    opened = []

    async def fake_open(_s):
        opened.append(1)

    monkeypatch.setattr(rag_mod, "open_rag", fake_open)
    monkeypatch.setattr(rag_mod, "make_embedding_func", lambda _s: pytest.fail("index 임베딩으로 바꾸면 안 돼요"))
    app = create_app(deps={"settings": s, "llm": FakeLLM(), "retriever": LazyLightRAGRetriever(s, GRAPH)})
    r = TestClient(app).post("/v1/analogy", json={"sentence": "강화 확률이 낮아요."}, headers={"X-Install-Token": "t"})
    assert r.status_code == 503
    assert r.json()["error"] == "검색 모델이 아직 준비되지 않았어요."
    assert not opened
    rank = TestClient(app).get("/health").json()["rank"]  # 할 일은 /health에
    assert rank["ready"] is False and "E5_MODEL_DIR" in rank["reason"] and rank["embedder"] == "e5"


def test_make_rescorer_e5는_미리_계산_벡터와_접두어를_쓴다(tmp_path, monkeypatch):
    monkeypatch.setattr(e5, "missing_reason", lambda *a, **k: None)  # CI에는 node_modules가 없다
    s = _settings(rescore_embedder="e5", e5_model_dir=_model_dir(tmp_path), e5_node=sys.executable,
                  vectors_path=str(VECTORS))
    rs = make_rescorer(s, GRAPH, lambda: pytest.fail("index 임베딩을 부르면 안 돼요"))
    assert rs._query_prefix == "query: " and rs._passage_prefix == "passage: "
    assert len(rs._precomputed) == json.loads(VECTORS.read_text(encoding="utf-8"))["count"]
    asyncio.run(rs.close())


def test_debug_임베더_이름():
    emb = {"provider": "ollama", "model": "bge-m3"}
    assert rank_embedder_id(_settings(rank_mode="score", rescore_embedder="e5"), emb) == "wasm:Xenova/multilingual-e5-base@q8"
    assert rank_embedder_id(_settings(rank_mode="score", rescore_embedder="index"), emb) == "ollama:bge-m3"
    assert rank_embedder_id(_settings(rank_mode="context", rescore_embedder="e5"), emb) == "ollama:bge-m3"


# ---- 실제 보조 프로세스(노드·모델이 있을 때만) ----

_REAL = shutil.which("node") and (Path(str(Settings.from_env({}).e5_model_dir)) / "onnx" / "model_quantized.onnx").is_file() \
    and (REPO_ROOT / "node_modules" / "onnxruntime-web").is_dir()


@pytest.mark.skipif(not _REAL, reason="node·e5 모델·onnxruntime-web이 있는 개발 기기에서만")
def test_실제_보조_프로세스는_확장_미리_계산_벡터와_비트가_같다():
    s = Settings.from_env({})
    side = e5.E5Sidecar(s.e5_model_dir)
    vf = json.loads(VECTORS.read_text(encoding="utf-8"))
    retrieval = rescore.retrieval_for(rescore.load_retrieval(ADMIN), GRAPH)
    texts = [t for k, t in rescore.embed_items(GRAPH, retrieval) if k.startswith("node:")][:3]

    async def go():
        try:
            return await side.embed(["passage: " + t for t in texts])
        finally:
            await side.close()

    got = asyncio.run(go())
    for t, v in zip(texts, got):
        want = e5.decode_vector(vf["vectors"][e5.text_hash(t)], vf["dim"])
        assert struct.pack(f"<{len(v)}f", *v) == struct.pack(f"<{len(want)}f", *want)


def test_보조_프로세스_의존성은_확장과_같은_판본():
    """확장 오프스크린 번들(루트 package-lock)과 같은 onnxruntime-web·토크나이저여야 벡터가 같다."""
    root = json.loads((REPO_ROOT / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    side = json.loads((REPO_ROOT / "server" / "e5" / "package.json").read_text(encoding="utf-8"))["dependencies"]
    lock = json.loads((REPO_ROOT / "server" / "e5" / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    for name in ("onnxruntime-web", "@huggingface/tokenizers"):
        want = root[f"node_modules/{name}"]["version"]
        assert side[name] == want
        assert lock[f"node_modules/{name}"]["version"] == want
