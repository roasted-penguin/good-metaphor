"""서버 점수 순위(T-183) 순수 함수: 브라우저 retrieve()와 같은 답인지 기준 파일로, 그리고 고정 벡터로 직접."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import rescore
from app.config import REPO_ROOT

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "rescore_parity.json").read_text(encoding="utf-8"))


def _cases():
    return [pytest.param(c, id=f"{c['setting']}-{c['query']}") for c in FIXTURE["cases"]]


@pytest.mark.parametrize("case", _cases())
def test_브라우저_retrieve와_순위_점수가_같다(case):
    graph, vecs = FIXTURE["graph"], FIXTURE["vecs"]
    query = FIXTURE["queries"][case["query"]]
    retrieval = rescore.retrieval_for(FIXTURE["settings"][case["setting"]], graph)
    out = rescore.score_nodes(query["q"], graph, vecs, retrieval, alias_text=query["aliasText"],
                              pool=query.get("pool"), top_k=99)
    assert [c["node"]["id"] for c in out] == [r["id"] for r in case["ranked"]]
    for got, want in zip(out, case["ranked"]):
        assert got["score"] == pytest.approx(want["score"], abs=1e-4)
        assert got["direct"] == pytest.approx(want["direct"], abs=1e-4)
        assert got["tagId"] == want["tag"]
        assert got["tagSim"] == pytest.approx(want["tagSim"], abs=1e-4)


def test_실제_그래프_별칭_스냅숏으로_가산_대상과_단서가_같다():
    snap = FIXTURE["alias"]["snapshot"]
    wrong = []
    for e in FIXTURE["alias"]["expected"]:
        t = e["sentence"]
        cue = rescore.maple_cue(t, snap)
        boosted = [n["id"] for n in snap["nodes"]
                   if rescore.alias_match(t, n.get("aliases")) or (rescore.alias_match(t, n.get("weakAliases")) and cue)]
        if cue != e["cue"] or boosted != e["boosted"]:
            wrong.append((t, cue, boosted, e))
    assert not wrong


@pytest.mark.parametrize("mode", ["joined", "max"])
def test_임베딩_글이_embedItems와_같다(mode):
    r = {} if mode == "joined" else {"tagVectorMode": "max", "nodeTextMode": "desc"}
    got = [list(x) for x in rescore.embed_items(FIXTURE["graph"], r)]
    assert got == FIXTURE["texts"][mode]


# ---- 고정 벡터로 직접 ----

G = {
    "cueWords": ["메소"],
    "tags": [{"id": "A", "label": "가"}, {"id": "B", "label": "나"}],
    "nodes": [
        {"id": "n1", "label": "하나", "facts": [], "tags": ["A"], "aliases": ["주보"]},
        {"id": "n2", "label": "둘", "facts": [], "tags": ["B"], "weakAliases": ["세금"]},
    ],
}
V = {"tag:A": [1, 0, 0], "tag:B": [0, 1, 0], "node:n1": [0, 1, 0.2], "node:n2": [0.2, 0, 1]}


def test_직접만이면_n2_태그를_섞으면_n1():
    q = [1, 0, 0.3]
    assert rescore.score_nodes(q, G, V, {"directWeight": 1, "tagWeight": 0})[0]["node"]["id"] == "n2"
    assert rescore.score_nodes(q, G, V, {"directWeight": 0.45, "tagWeight": 0.55})[0]["node"]["id"] == "n1"


def test_감점은_태그_점수에서_빠지고_결과_tagSim은_감점_전():
    q = [1, 0, 0]
    out = rescore.score_nodes(q, G, V, {"directWeight": 0, "tagWeight": 1, "tagPenalty": {"A": 0.25}}, top_k=2)
    assert out[0]["node"]["id"] == "n1"
    assert out[0]["score"] == pytest.approx(0.75)
    assert out[0]["tagSim"] == pytest.approx(1.0)


def test_약한_별칭은_메이플_단서가_있을_때만():
    q = [0, 0, 1]
    r = {"directWeight": 0, "tagWeight": 0, "aliasBoost": 0.08}
    s = {c["node"]["id"]: c["score"] for c in rescore.score_nodes(q, G, V, r, alias_text="세금 신고", top_k=2)}
    assert s["n2"] == 0
    s = {c["node"]["id"]: c["score"] for c in rescore.score_nodes(q, G, V, r, alias_text="메소가 세금으로", top_k=2)}
    assert s["n2"] == pytest.approx(0.08)


def test_pool이_있으면_그_노드만():
    out = rescore.score_nodes([1, 0, 0], G, V, {}, pool=["n2"], top_k=3)
    assert [c["node"]["id"] for c in out] == ["n2"]


def test_예문_벡터는_최대값을_쓴다():
    vecs = {"tag:A": [0, 1], "tag:A#1": [1, 0], "tag:A#2": [0.6, 0.8]}
    assert rescore.tag_similarity([1, 0], "A", vecs) == pytest.approx(1.0)
    assert rescore.tag_similarity([1, 0], "Z", vecs) is None


def test_별칭_경계():
    assert rescore.alias_match("셔틀 버스", ["버스"])
    assert not rescore.alias_match("셔틀버스", ["버스"])
    assert rescore.alias_match("(주보)", ["주보"])
    assert rescore.cue_word_match("메소에서는", ["메소"])
    assert not rescore.cue_word_match("메소포타미아", ["메소"])
    assert rescore.cue_word_match("메소하다가", ["메소"])


def test_admin_json의_retrieval을_읽는다(tmp_path):
    r = rescore.load_retrieval(REPO_ROOT / "extension" / "config" / "admin.json")
    assert r["directWeight"] == 0.45 and "aliasBoost" in r
    assert not any(k.startswith("_") for k in r)
    assert rescore.load_retrieval(tmp_path / "없음.json") == rescore.DEFAULT_RETRIEVAL


def test_retrieval_for는_그래프_감점이_덮어쓴다():
    r = rescore.retrieval_for({"tagPenalty": {"a": 0.1, "b": 0.2}}, {"tagPenalty": {"b": 0}})
    assert r["tagPenalty"] == {"a": 0.1, "b": 0}
