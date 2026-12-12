"""20청크 추출 A/B 하네스(T-413) 순수 함수 테스트. 네트워크·Ollama 호출 없음."""
import json
from pathlib import Path

import pytest

from app.config import load_common_graph
from app.extract import TAG_LINK_MARK, TAG_VERIFY_MARK, build_extraction_config
from tools import ab_extract as ab

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMON_GRAPH = REPO_ROOT / "extension" / "data" / "common" / "maplestory.json"


@pytest.fixture(scope="module")
def graph() -> dict:
    return load_common_graph(COMMON_GRAPH)


@pytest.fixture(scope="module")
def vocab(graph) -> list[str]:
    return build_extraction_config(graph)["vocabulary"]


def test_html_to_text_takes_only_target_block_and_skips_script():
    html = """<div class="top">메뉴</div>
    <div class="guide_content"><h3>스타포스</h3><p>메소를&nbsp;써서 <b>강화</b></p>
    <script>var x = 1;</script><div><p>파괴될 수 있음</p></div></div>
    <div class="reply_text">댓글은 빼야 해요</div>"""
    text = ab.html_to_text(html, "guide_content")
    assert text.splitlines()[0] == "스타포스"
    assert "메소를 써서 강화" in text and "파괴될 수 있음" in text
    assert "메뉴" not in text and "var x" not in text and "댓글" not in text


def test_pick_chunk_counts_distinct_terms_and_prefers_earlier_on_tie():
    terms = ["스타포스 강화", "메소", "결정석"]
    chunks = ["메소 메소 메소 메소", "스타포스강화에 메소를 쓰고 결정석을 판다", "메소와 결정석"]
    assert ab.pick_chunk(chunks, terms) == 1  # 되풀이보다 종류 수, 띄어쓰기 무시
    assert ab.pick_chunk(["메소", "결정석"], terms) == 0


def test_example_entity_names_are_game_entities_from_prompt_examples():
    names = ab.example_entity_names()
    assert {"스타포스 강화", "메소", "주간 보스", "결정석"} <= names
    assert "확률형 강화" not in names  # 추상구조는 통제 어휘라 베끼기 검사에서 뺀다


def test_chunk_metrics_link_rate_types_and_example_copy(vocab):
    text = "몬스터파크는 하루 입장 횟수가 정해진 사냥터다. 메소를 내고 입장한다."
    ents = [
        {"name": "몬스터파크", "type": "게임시스템"},
        {"name": "메소", "type": "재화"},
        {"name": "결정석", "type": "아이템"},  # 원문에 없는 예시 엔티티(베낌)
        {"name": "기간당 한도", "type": "추상구조"},
        {"name": "목록밖구조", "type": "추상구조"},  # 후처리가 버림(목록 밖 추상구조)
        {"name": "입장권", "type": "Other"},  # 후처리가 버림(목록 밖 유형, T-413)
        {"name": "사냥", "type": "활동"},
    ]
    rels = [
        {"source": "몬스터파크", "target": "기간당 한도"},
        {"source": "메소", "target": "목록밖구조"},  # 버려진 엔티티와의 관계도 버림
        {"source": "결정석", "target": "확률형 강화"},  # 엔티티로 선언 안 했어도 통제 어휘 끝이면 연결
    ]
    m = ab.chunk_metrics(text, ents, rels, vocab, seed_labels=["몬스터 파크", "메소"],
                         example_names=ab.example_entity_names())
    assert m["rawEntities"] == 7 and m["entities"] == 4 and m["dropped"] == 3  # 목록밖구조·Other·활동
    assert m["relationships"] == 2
    assert m["typeOther"] == 1 and m["typeOutside"] == 2
    # 게임 개념 = 몬스터파크·메소·결정석(Other·활동은 목록 밖이라 뺌), 연결 = 몬스터파크·결정석
    assert m["gameEntities"] == 3 and m["linkedGame"] == 2 and m["tags"] == 1
    assert m["copiedExamples"] == ["결정석"]  # 메소는 원문에 있어 베낌이 아니다
    assert m["ungroundedGame"] == 1
    assert m["seedNameHits"] == ["메소"]


def test_chunk_metrics_relationship_direction_and_type_normalized(vocab):
    # 유형은 LightRAG처럼 공백을 지워 비교하고, 관계는 방향과 상관없이 연결로 센다
    ents = [{"name": "스타포스 강화", "type": "게임 시스템"}, {"name": "확률형 강화", "type": "추상구조"}]
    rels = [{"source": "확률형 강화", "target": "스타포스 강화"}]
    m = ab.chunk_metrics("스타포스 강화", ents, rels, vocab)
    assert m["gameEntities"] == 1 and m["linkedGame"] == 1


def _row(game, linked, ents=4, rels=2, secs=10.0, other=0, outside=0, raw=4, copied=(), systems=None,
         linked_sys=None, gp=0, ga=0, json_mode=None, ok=None, bad=0, unjudged=0, correct_sys=None):
    """systems·linked_sys를 안 주면 게임 개념이 모두 게임시스템인 청크로 본다.
    손 판정(T-236)을 안 주면 연결이 모두 맞음으로 판정된 청크(ok = 연결 수, 맞는 시스템 = 연결된 시스템)."""
    linked_sys = linked if linked_sys is None else linked_sys
    return {"seconds": secs, "promptTokens": 3000, "outputTokens": 500, "jsonMode": json_mode, "metrics": {
        "pairOk": linked if ok is None else ok, "pairBad": bad, "pairUnjudged": unjudged,
        "correctSystems": linked_sys if correct_sys is None else correct_sys,
        "entities": ents, "relationships": rels, "rawEntities": raw, "rawRelationships": rels,
        "typeOther": other, "typeOutside": outside, "dropped": 0, "gameEntities": game,
        "linkedGame": linked, "gameSystems": game if systems is None else systems,
        "linkedSystems": linked_sys, "graphPairs": gp, "graphAgree": ga,
        "tags": 1, "copiedExamples": list(copied), "ungroundedGame": 0, "seedNameHits": []}}


def test_summarize_pools_link_rate_and_excludes_failures():
    rows = [_row(4, 3), _row(6, 4, other=1, outside=2, raw=10, copied=["결정석"]),
            {"seconds": 600.0, "error": "ReadTimeout"}]
    s = ab.summarize(rows)
    assert s["chunks"] == 3 and s["parseFail"] == 1 and s["parseFailRate"] == pytest.approx(1 / 3)
    assert s["linkRate"] == pytest.approx(7 / 10) and s["chunksWithLink"] == 2
    assert s["entitiesPerChunk"] == 4 and s["relationshipsPerChunk"] == 2
    assert s["typeOtherRate"] == pytest.approx(1 / 14) and s["typeOutsideRate"] == pytest.approx(2 / 14)
    assert s["copiedExamples"] == 1
    assert s["secondsPerChunk"] == pytest.approx(620 / 3) and s["secondsMax"] == 600


def test_passes_and_choose_default():
    good = ab.summarize([_row(10, 8)] * 20)
    slow_good = ab.summarize([_row(10, 8, secs=50)] * 20)
    low_link = ab.summarize([_row(10, 6)] * 20)
    fails = ab.summarize([_row(10, 9)] * 18 + [{"seconds": 1, "error": "parse"}] * 2)  # 10% 실패
    assert ab.passes(good) and not ab.passes(low_link) and not ab.passes(fails)
    assert ab.passes(ab.summarize([_row(10, 7)] * 19 + [{"seconds": 1, "error": "x"}]))  # 경계: 5%·70%
    assert ab.gate_misses(good) == [] and ab.gate_misses(fails) == ["파싱"]
    assert ab.gate_misses(low_link) == ["맞는 연결"]
    assert ab.choose_default({"a": slow_good, "b": good, "c": low_link}) == "b"  # 연결률 같으면 빠른 쪽
    assert ab.choose_default({"c": low_link, "d": fails}) is None


def test_gate_needs_precision_and_counts_only_correct_links():
    """T-236 관문: 손 판정 정밀도 ≥ 80%(미판정 0), 맞는 연결률 ≥ 70%. 틀린 연결은 연결률에 들어가지 않는다."""
    # 시스템 10개 모두 연결(옛 관문 100%)이지만 맞는 건 6개 → 정밀도 60%·맞는 연결률 60%
    s = ab.summarize([_row(10, 10, ok=6, bad=4, correct_sys=6)] * 20)
    assert s["systemLinkRate"] == 1.0 and s["precision"] == pytest.approx(0.6) and s["correctLinkRate"] == 0.6
    assert ab.gate_misses(s) == ["정밀도", "맞는 연결"]
    # 정밀도 경계 80%(8/10)·맞는 연결 70%면 통과
    s = ab.summarize([_row(10, 10, ok=8, bad=2, correct_sys=7)] * 20)
    assert ab.passes(s)
    # 미판정 연결이 하나라도 남으면 판정하지 않는다(미달로 표시)
    s = ab.summarize([_row(10, 8, unjudged=1)] + [_row(10, 8)] * 19)
    assert ab.gate_misses(s) == ["미판정"]
    # 판정이 하나도 없으면(손 판정 파일 밖 조합) 미판정
    assert "미판정" in ab.gate_misses(ab.summarize([_row(10, 8, ok=0, correct_sys=0)] * 20))


def test_gate_uses_system_link_rate_not_all_entities():
    """분모는 게임시스템만(T-209부터). 아이템·지역 나열이 많아도 시스템이 맞게 이어져 있으면 통과."""
    # 청크마다 게임 개념 10개(시스템 2 + 아이템·지역 8), 시스템 2개 모두 연결 → 전체 20%, 시스템 100%
    s = ab.summarize([_row(10, 2, systems=2, linked_sys=2)] * 20)
    assert s["linkRate"] == pytest.approx(0.2) and s["systemLinkRate"] == 1.0
    assert ab.passes(s)
    # 반대로 아이템만 잔뜩 잇고 시스템은 안 이으면 전체 연결률이 높아도 미달
    s = ab.summarize([_row(10, 8, systems=2, linked_sys=0)] * 20)
    assert s["linkRate"] == pytest.approx(0.8) and not ab.passes(s) and ab.gate_misses(s) == ["맞는 연결"]


def test_gate_requires_chunk_coverage():
    """시스템을 거의 안 뽑아 비율만 높은 조합을 막는다: 맞는 연결 청크가 80% 미만이면 미달."""
    rows = [_row(3, 1, systems=1, linked_sys=1)] * 15 + [_row(3, 0, systems=0, linked_sys=0)] * 5
    s = ab.summarize(rows)
    assert s["correctLinkRate"] == 1.0 and s["correctChunkRate"] == pytest.approx(0.75)
    assert not ab.passes(s) and ab.gate_misses(s) == ["청크"]
    assert ab.passes(ab.summarize([_row(3, 1, systems=1, linked_sys=1)] * 16 + [_row(3, 0, systems=0, linked_sys=0)] * 4))


def test_summarize_graph_agree_and_json_mode():
    s = ab.summarize([_row(4, 3, gp=3, ga=2, json_mode=True), _row(4, 3, gp=1, ga=0, json_mode=False),
                      {"seconds": 1, "error": "parse", "jsonMode": True}])
    assert s["graphPairs"] == 4 and s["graphAgree"] == 2 and s["graphAgreeRate"] == 0.5
    assert s["jsonModeChunks"] == 2  # 실패한 청크도 JSON 모드로 보냈으면 센다


def test_chunk_metrics_counts_systems_and_graph_agreement(vocab, graph):
    known = ab.graph_tag_pairs(graph)
    text = "스타포스 강화는 메소를 내고 별을 붙인다. 버닝 필드는 추가 경험치를 준다. 솔 에르다가 필요하다."
    ents = [
        {"name": "스타포스 강화", "type": "게임시스템"},
        {"name": "버닝 필드", "type": "게임시스템"},
        {"name": "솔 에르다", "type": "아이템"},
        {"name": "솔 에르다", "type": "게임시스템"},  # 같은 이름을 시스템으로도 선언하면 시스템으로 센다
        {"name": "메소", "type": "재화"},
    ]
    rels = [
        {"source": "스타포스 강화", "target": "확률형 강화"},  # 그래프 starforce tags에 있음
        {"source": "스타포스 강화", "target": "최소 요구 조건"},  # 그래프에 없는 짝
        {"source": "확률형 강화", "target": "스타포스 강화"},  # 방향만 반대인 같은 짝은 한 번
        {"source": "메소", "target": "화폐 가치 하락"},  # 메소 tags에 있음, 재화라 시스템 연결은 아님
    ]
    m = ab.chunk_metrics(text, ents, rels, vocab, known_pairs=known)
    assert m["gameSystems"] == 3 and m["linkedSystems"] == 1
    assert m["gameEntities"] == 4 and m["linkedGame"] == 2
    assert m["graphPairs"] == 3 and m["graphAgree"] == 2
    # known_pairs가 없으면 그래프 일치는 0
    assert ab.chunk_metrics(text, ents, rels, vocab)["graphPairs"] == 0


def test_chunk_metrics_judges_pairs_with_hand_labels(vocab):
    """T-236 관문 재료: 연결마다 손 판정(청크·개념·태그, 공백 무시)과 대조, 맞는 연결이 있는 게임시스템 수."""
    ents = [{"name": "몬스터파크", "type": "게임시스템"}, {"name": "버닝 필드", "type": "게임시스템"},
            {"name": "파티 퀘스트", "type": "게임시스템"}]
    rels = [{"source": "몬스터파크", "target": "기간당 한도"}, {"source": "버닝 필드", "target": "수확 체감"},
            {"source": "파티 퀘스트", "target": "최소 요구 조건"}]
    labels = {("c", "몬스터파크", "기간당한도"): True, ("c", "버닝필드", "수확체감"): False}
    m = ab.chunk_metrics("몬스터파크 버닝 필드 파티 퀘스트", ents, rels, vocab, labels=labels, chunk="c")
    assert (m["pairOk"], m["pairBad"], m["pairUnjudged"], m["correctSystems"]) == (1, 1, 1, 1)
    assert m["linkedSystems"] == 3 and ["몬스터파크", "기간당 한도"] in m["pairs"]
    other = ab.chunk_metrics("x", ents, rels, vocab, labels=labels, chunk="다른 청크")  # 청크가 다르면 미판정
    assert other["pairUnjudged"] == 3 and other["correctSystems"] == 0


def test_graph_tag_pairs_maps_labels_and_aliases_to_tag_labels(graph):
    known = ab.graph_tag_pairs(graph)
    assert {"확률형강화", "단계별비용증가"} <= known["스타포스강화"]
    assert known["프텍"] == known["스타포스강화"]  # 별칭도 같은 태그
    assert "시간당효율" in known["주간보스와결정석"]


def test_combo_key_keeps_v1_key_and_suffixes_other_prompts():
    assert ab.combo_key("gemma4:12b", False) == "gemma4:12b think=off"  # T-413·T-185 결과 줄과 같은 키
    assert ab.combo_key("gemma4:12b", False, "v1") == "gemma4:12b think=off"
    assert ab.combo_key("gemma4:12b-it-qat", False, "v2") == "gemma4:12b-it-qat think=off prompt=v2"


def test_example_entity_names_per_prompt():
    assert "파티" in ab.example_entity_names("v2") and "파티" not in ab.example_entity_names("v1")
    assert "확률형 강화" not in ab.example_entity_names("v2")


def test_main_rejects_unknown_prompt(tmp_path):
    with pytest.raises(SystemExit):
        ab.main(["--prompt", "v9", "--out", str(tmp_path)])


def test_format_table_has_row_per_combo():
    s = {ab.combo_key("gemma4:12b", False): ab.summarize([_row(10, 8)] * 2)}
    table = ab.format_table(s, {ab.combo_key("gemma4:12b", False): {"psSize": 9.6e9, "rss": 4e8}})
    lines = table.splitlines()
    assert len(lines) == 3 and "gemma4:12b think=off" in lines[2]
    assert "9.6GB" in lines[2] and "통과" in lines[2]
    s = {ab.combo_key("qwen3.5:9b", False): ab.summarize([_row(10, 8, systems=4, linked_sys=1)] * 2)}
    assert "미달(맞는 연결)" in ab.format_table(s).splitlines()[2]
    assert "손 판정 정밀도(관문" in table and "게임시스템 연결률(참고)" in table


def test_fixture_is_official_sources_only_and_chunk_sized():
    data = json.loads(ab.FIXTURE.read_text(encoding="utf-8"))
    chunks = data["chunks"]
    assert len(chunks) == 20 and len({c["id"] for c in chunks}) == 20
    assert sum(c["kind"] == "guide" for c in chunks) == 14 and sum(c["kind"] == "patch" for c in chunks) == 6
    for c in chunks:
        assert c["url"].startswith("https://maplestory.nexon.com/")  # D-5: 공식 출처만
        assert 0 < len(c["text"]) <= 1200  # 운영 청크 크기(chunk_text)


def test_hopeless_when_failures_exceed_allowed():
    # 20청크 × 5% = 1개까지 허용
    assert not ab.hopeless(1, 20) and ab.hopeless(2, 20)
    assert ab.hopeless(1, 10)  # 10청크면 0개 허용


def test_pending_chunks_skips_rows_already_recorded_for_that_combo():
    chunks = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    on, off = ab.combo_key("gemma4:12b", True), ab.combo_key("gemma4:12b", False)
    rows = [{"combo": on, "chunk": "a"}, {"combo": on, "chunk": "c", "error": "ReadTimeout"},
            {"combo": off, "chunk": "b"}]
    # 실패 줄도 기록된 것이라 다시 돌리지 않는다(결과를 덮지 않게). 다른 조합 줄은 상관없다
    assert [c["id"] for c in ab.pending_chunks(chunks, rows, on)] == ["b"]
    assert [c["id"] for c in ab.pending_chunks(chunks, rows, off)] == ["a", "c"]
    assert ab.pending_chunks(chunks, [], ab.combo_key("qwen3.5:9b", True)) == chunks


def test_run_one_records_json_mode_from_chat():
    async def chat(text):
        return {"message": {"content": '{"entities": [], "relationships": []}'}, "eval_count": 3}

    chat.json_mode = lambda: True
    r = ab.run_one(chat, "글")
    assert r["jsonMode"] is True and r["entitiesRaw"] == [] and "error" not in r

    async def plain(text):
        return {"message": {"content": "아님"}}

    r = ab.run_one(plain, "글")
    assert r["jsonMode"] is None and r["error"].startswith("parse")


def test_deadline_from_next_occurrence_crosses_midnight():
    from datetime import datetime

    assert ab.deadline_from(datetime(2026, 11, 23, 23, 5), "06:40") == datetime(2026, 11, 24, 6, 40)
    assert ab.deadline_from(datetime(2026, 11, 24, 1, 0), "06:40") == datetime(2026, 11, 24, 6, 40)
    with pytest.raises(ValueError):
        ab.deadline_from(datetime(2026, 11, 24, 1, 0), "25:00")


def test_should_abort_on_lost_connection_or_config_but_not_timeout():
    import httpx

    from app.extract_worker import ExtractConfigError, ExtractConnectionError

    def wrapped(cause):
        try:
            raise ExtractConnectionError("끊김") from cause
        except ExtractConnectionError as e:
            return e

    assert ab.should_abort(wrapped(httpx.ConnectError("refused")))
    assert ab.should_abort(ExtractConfigError("404 모델 없음"))
    assert not ab.should_abort(wrapped(httpx.ReadTimeout("느림")))  # 느린 건 그 청크 실패로 센다
    assert not ab.should_abort(ValueError("parse"))


def test_run_one_marks_abort_without_hiding_error():
    import httpx

    from app.extract_worker import ExtractConnectionError

    async def down(text):
        raise ExtractConnectionError("맥 Ollama 연결이 끊겼어요") from httpx.ConnectError("refused")

    r = ab.run_one(down, "글")
    assert r["abort"] is True and "ExtractConnectionError" in r["error"]


def test_run_ab_prompts_resume_abort_and_deadline(tmp_path):
    """가짜 Ollama로 run_ab: 프롬프트별 조합 키·줄, 이어 돌리기, 모델 없음(404)·마감이면 줄 없이 멈춤(T-209)."""
    from datetime import datetime, timedelta

    from tests.test_extract_worker import FakeOllama

    fake = FakeOllama()
    fake.start()
    try:
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, prompts=["v1", "v2"])
        rows = ab._load_rows(tmp_path / "rows.jsonl")
        assert [(r["combo"], r["prompt"]) for r in rows] == [("m think=off", "v1")] * 2 + [("m think=off prompt=v2", "v2")] * 2
        assert all(r["jsonMode"] is True and not r.get("error") for r in rows)
        systems = [c["messages"][0]["content"] for c in fake.chat_calls]
        assert sum("[관계 규칙]" in s for s in systems) == 3  # v2 데움 1 + 청크 2
        calls = len(fake.chat_calls)
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, prompts=["v1", "v2"])  # 이어 돌리기: 할 것 없음
        assert len(fake.chat_calls) == calls
        ab.run_ab(["p"], [False], 2, tmp_path, base=fake.url, deadline=datetime.now() - timedelta(minutes=1))
        assert len(fake.chat_calls) == calls  # 마감이 지나 시작하지 않음
        fake.chat_status = 404  # 모델을 안 받음
        ab.run_ab(["n"], [False], 2, tmp_path, base=fake.url)
        assert len(ab._load_rows(tmp_path / "rows.jsonl")) == 4  # 실패 줄을 남기지 않음
    finally:
        fake.stop()


# ── 2단계(T-233) ─────────────────────────────────────


def test_combo_key_suffixes_two_steps():
    assert ab.combo_key("gemma4:12b", False, "v1", "one") == "gemma4:12b think=off"
    assert ab.combo_key("gemma4:12b", False, "v1", "two") == "gemma4:12b think=off steps=two"
    assert ab.combo_key("m", False, "v2", "two") == "m think=off prompt=v2 steps=two"
    assert ab.combo_key("m", False, "v1", "two", "v2") == "m think=off steps=two tag=v2"  # T-236
    assert ab.combo_key("m", False, "v1", "one", "v2") == "m think=off"  # 한 단계엔 2단계 프롬프트가 없음


def test_main_rejects_unknown_tag_prompt(tmp_path):
    with pytest.raises(SystemExit):
        ab.main(["--steps", "two", "--tag-prompt", "v9", "--out", str(tmp_path)])


def test_main_rejects_unknown_steps(tmp_path):
    with pytest.raises(SystemExit):
        ab.main(["--steps", "three", "--out", str(tmp_path)])


def _two_row(step2, ents=None, rels=None, prompt="v1"):
    return {"steps": "two", "prompt": prompt, "step1Seconds": 100.0, "step2Seconds": 20.0, "seconds": 120.0,
            "entitiesRaw": ents if ents is not None else [
                {"name": "몬스터파크", "type": "게임시스템"}, {"name": "결정석", "type": "아이템"}],
            "relationshipsRaw": rels or [], "step2": step2}


def test_apply_steps_adds_step2_links_and_drops_example_copies(vocab, graph):
    text = "몬스터파크는 하루 입장 횟수가 정해진 사냥터다."
    row = _two_row([
        {"entity": "몬스터파크", "seconds": 10.0,
         "content": json.dumps({"tags": [{"label": "기간당 한도", "confidence": 0.9, "evidence": "하루 입장 횟수가 정해진"},
                                          {"label": "단계적 해금", "confidence": 0.3, "evidence": "사냥터"}]},
                               ensure_ascii=False)},
    ])
    ents, rels, info = ab.apply_steps(row, text, vocab, graph)
    assert [e["name"] for e in ents] == ["몬스터파크", "기간당 한도"]  # 결정석은 예시 베낌으로 버림
    assert rels == [{"source": "몬스터파크", "target": "기간당 한도", "keywords": "추상구조",
                     "description": "하루 입장 횟수가 정해진"}]
    assert info["exampleDropped"] == ["결정석"] and info["linkedByStep2"] == 1 and info["added"] == 1
    assert info["why"]["low"] == 1 and info["calls"] == 1 and info["callFails"] == 0
    m = ab.chunk_metrics(text, ents, rels, vocab, example_names=ab.example_entity_names())
    assert m["gameSystems"] == 1 and m["linkedSystems"] == 1 and m["copiedExamples"] == []
    # 문턱을 낮추면 둘 다(표만 다시 계산, 모델 없이)
    _, rels, _ = ab.apply_steps(row, text, vocab, graph, threshold=0.2)
    assert len(rels) == 2


def test_apply_steps_tag_prompt_v2_checks_subject_and_lists_links(vocab, graph):
    text = "버닝 단계가 높을수록 추가 경험치 획득량 증가. 몬스터파크는 하루 7회까지 클리어 가능."
    content = json.dumps({"tags": [
        {"label": "한시적 배율 효과", "confidence": 0.95, "evidence": "버닝 단계가 높을수록", "subject": "버닝 필드"},
        {"label": "기간당 한도", "confidence": 0.9, "evidence": "하루 7회까지", "subject": "몬스터파크"}]}, ensure_ascii=False)
    row = _two_row([{"entity": "몬스터파크", "seconds": 1.0, "content": content}],
                   ents=[{"name": "몬스터파크", "type": "게임시스템"}])
    _, rels, info = ab.apply_steps(row, text, vocab, graph)  # v1 줄: subject를 보지 않음
    assert len(rels) == 2 and info["why"]["subject"] == 0
    assert info["links"] == [["몬스터파크", "한시적 배율 효과"], ["몬스터파크", "기간당 한도"]]
    _, rels, info = ab.apply_steps({**row, "tagPrompt": "v2"}, text, vocab, graph)
    assert [r["target"] for r in rels] == ["기간당 한도"] and info["why"]["subject"] == 1


def test_tag_labels_fixture_is_well_formed(vocab):
    """손 판정 파일(T-236, T-238 홀드아웃, T-240 wide 연결, T-242 1단계 v3 연결, T-245 2단계 v3·retype 연결, T-246 기본 재실행·glean 연결 더함): 청크는 고정본·홀드아웃에, 라벨은 통제 어휘에, 같은 (청크, 개념, 태그)는 한 번."""
    data = json.loads(ab.TAG_LABELS.read_text(encoding="utf-8"))
    tune = {c["id"] for c in json.loads(ab.FIXTURE.read_text(encoding="utf-8"))["chunks"]}
    hold = {c["id"] for c in json.loads(ab.HOLDOUT_FIXTURE.read_text(encoding="utf-8"))["chunks"]}
    labels = data["labels"]
    assert len(labels) == 213 and sum(x["ok"] for x in labels) == 120
    assert all(x["chunk"] in tune | hold and x["label"] in vocab and isinstance(x["ok"], bool) for x in labels)
    assert {x["from"] for x in labels} == {"2단계 v1", "2단계 v2", "1단계(한 번 추출)", "1단계(2단계 실행)",
                                          "홀드아웃 2단계 v2(T-238)", "고정본 2단계 wide(T-240)", "홀드아웃 2단계 wide(T-240)",
                                          "고정본 1단계 v3(T-242)", "홀드아웃 1단계 v3(T-242)", "고정본 2단계 v3·retype(T-245)", "홀드아웃 2단계 v3·retype(T-245)",
                                          "홀드아웃 기본 재실행(T-246)", "고정본 기본 재실행(T-246)", "고정본 glean(T-246)"}
    held = [x for x in labels if x["chunk"] in hold]
    assert len(held) == 90 and all(x["from"].startswith("홀드아웃") for x in held)
    assert all(x["chunk"] in tune for x in labels if x["from"] == "고정본 2단계 wide(T-240)")
    assert len(ab.load_tag_labels()) == len(labels)  # 같은 (청크, 개념, 태그)는 한 번
    assert all(x.get("why") for x in labels if not x["ok"])  # 틀린 것엔 이유
    assert len(ab.load_tag_labels()) == len(labels)
    assert ab.load_tag_labels(Path("/없는/파일.json")) == {}


def test_summarize_steps_counts_hand_labels():
    rows = [{"chunk": "c1", "metrics": {"entities": 1}, "step1Seconds": 1, "step2Seconds": 1, "step2": [],
             "step2Info": {"calls": 2, "callFails": 0, "linkedByStep2": 2, "added": 3, "exampleDropped": [],
                           "why": {"subject": 1},
                           "links": [["몬스터 파크", "기간당 한도"], ["버닝", "수확 체감"], ["새 개념", "기간당 한도"]]}}]
    labels = {("c1", "몬스터파크", "기간당한도"): True, ("c1", "버닝", "수확체감"): False}
    st = ab.summarize_steps(rows, labels)
    assert (st["judgedOk"], st["judgedBad"], st["unjudged"]) == (1, 1, 1)  # 개념 이름은 공백 무시로 대조
    table = ab.format_step_table({"k": st})
    assert "1/2 (50%) (미판정 1)" in table and "대상 다름" in table
    assert ab.summarize_steps(rows)["unjudged"] == 3  # 판정 없으면 모두 미판정


def test_run_two_reuses_stored_step1(vocab):
    async def chat(text):  # 부르면 안 됨
        raise AssertionError("1단계를 다시 불렀어요")

    asked = []

    async def tag_chat(user):
        asked.append(user)
        return {"message": {"content": '{"tags": []}'}}

    prev = {"entitiesRaw": [{"name": "몬스터파크", "type": "게임시스템"}], "relationshipsRaw": [],
            "content": "{}", "step1Seconds": 123.0, "step2": [{"entity": "옛 답"}]}
    r = ab.run_two(chat, tag_chat, "몬스터파크", vocab, step1=prev)
    assert r["step1Reused"] is True and r["step1Seconds"] == 123.0 and len(asked) == 1
    assert [c["entity"] for c in r["step2"]] == ["몬스터파크"]  # 2단계는 새로
    assert r["seconds"] == pytest.approx(123.0 + r["step2Seconds"])


def test_apply_steps_counts_failed_calls_and_passes_one_step_rows(vocab, graph):
    row = _two_row([{"entity": "몬스터파크", "seconds": 600.0, "error": "ExtractConnectionError: ReadTimeout"},
                    {"entity": "몬스터파크", "seconds": 3.0, "content": "모르겠어요"}])
    ents, rels, info = ab.apply_steps(row, "몬스터파크", vocab, graph)
    assert info["calls"] == 2 and info["callFails"] == 2 and rels == []
    one = {"entitiesRaw": [{"name": "결정석", "type": "아이템"}], "relationshipsRaw": []}
    assert ab.apply_steps(one, "x", vocab, graph) == (one["entitiesRaw"], [], {})  # 한 단계 줄은 그대로


def test_run_two_records_step_timing_and_one_call_per_system(vocab):
    calls = []

    async def chat(text):
        return {"message": {"content": json.dumps({"entities": [
            {"name": "스타포스 강화", "type": "게임시스템"}, {"name": "HEXA 매트릭스", "type": "게임시스템"},
            {"name": "메소", "type": "재화"}], "relationships": []}, ensure_ascii=False)}}

    async def tag_chat(user):
        calls.append(user)
        return {"message": {"content": '{"tags": []}'}, "eval_count": 5}

    r = ab.run_two(chat, tag_chat, "스타포스 강화와 HEXA 매트릭스", vocab)
    assert [c["entity"] for c in r["step2"]] == ["스타포스 강화", "HEXA 매트릭스"] and len(calls) == 2
    assert r["seconds"] == pytest.approx(r["step1Seconds"] + r["step2Seconds"])
    assert all(c["content"] == '{"tags": []}' and c["outputTokens"] == 5 for c in r["step2"])

    async def broken(text):
        return {"message": {"content": "아님"}}

    r = ab.run_two(broken, tag_chat, "글", vocab)
    assert r["error"].startswith("parse") and r["step2"] == [] and len(calls) == 2  # 1단계 실패면 2단계 없음


def test_run_two_aborts_when_mac_drops_during_step2(vocab):
    import httpx

    from app.extract_worker import ExtractConnectionError

    async def chat(text):
        return {"message": {"content": '{"entities": [{"name": "파티", "type": "게임시스템"}], "relationships": []}'}}

    async def down(user):
        raise ExtractConnectionError("끊김") from httpx.ConnectError("refused")

    r = ab.run_two(chat, down, "파티", vocab)
    assert r["abort"] is True and "step2" not in r


def test_run_ab_two_steps_rows_resume_and_report(tmp_path):
    """가짜 Ollama로 --steps two: 줄에 단계 정보, 2단계는 게임시스템마다 한 번, 이어 돌리기, 표에 2단계 표."""
    from tests.test_extract_worker import FakeOllama

    fake = FakeOllama()
    # 1단계: 시스템 둘(태그 연결 없음) + 원문에 없는 예시 엔티티 결정석(베낌, 2단계로 묻지 않고 버림)
    fake.extraction = {"entities": [{"name": "레벨", "type": "게임시스템"}, {"name": "파티", "type": "게임시스템"},
                                    {"name": "결정석", "type": "아이템"}], "relationships": []}
    fake.start()
    try:
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["one", "two"], tag_prompt="v1")
        rows = ab._load_rows(tmp_path / "rows.jsonl")
        assert [(r["combo"], r["steps"]) for r in rows] == [("m think=off", "one")] * 2 + [("m think=off steps=two", "two")] * 2
        two = [r for r in rows if r["steps"] == "two"]
        assert all([c["entity"] for c in r["step2"]] == ["레벨", "파티"] for r in two)
        assert all(r["step1Seconds"] >= 0 and r["step2Seconds"] >= 0 and "step2" not in o for r in two for o in rows[:2])
        tag_calls = [c for c in fake.chat_calls if c["messages"][0]["content"].startswith(TAG_LINK_MARK)]
        assert len(tag_calls) == 4 and all(c["format"] == "json" for c in tag_calls)
        assert all("[개념] 레벨 (게임시스템)" in c["messages"][1]["content"] for c in tag_calls[::2])
        n = len(fake.chat_calls)
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["one", "two"], tag_prompt="v1")  # 이어 돌리기
        assert len(fake.chat_calls) == n

        table, summaries, _ = ab.report(tmp_path, 2)
        st = summaries["m think=off steps=two"]["steps"]
        assert st["calls"] == 4 and st["callFails"] == 0 and st["added"] == 4  # 확률형 강화(0.9)만, 0.4·목록 밖은 버림
        assert st["why"]["low"] == 4 and st["why"]["outside"] == 4 and st["exampleDropped"] == 2
        assert st["linkedByStep2"] == 4
        assert "| m think=off steps=two |" in table and "2단계 호출(실패)" in table
        assert summaries["m think=off"]["systemLinkRate"] == 0.0  # 한 단계: 연결 없음
        assert summaries["m think=off steps=two"]["systemLinkRate"] == 1.0
        assert summaries["m think=off steps=two"]["copiedExamples"] == 0 and summaries["m think=off"]["copiedExamples"] == 2
        # 문턱만 바꿔 다시(모델 호출 없음)
        _, summaries, _ = ab.report(tmp_path, 2, threshold=0.3)
        assert summaries["m think=off steps=two"]["steps"]["added"] == 8 and len(fake.chat_calls) == n
    finally:
        fake.stop()


def test_run_ab_tag_prompt_v2_reuses_step1_rows(tmp_path):
    """--steps two --tag-prompt v2 --reuse-step1: v1 2단계 줄의 1단계를 다시 쓰고 2단계만 v2 system으로 부른다."""
    from tests.test_extract_worker import FakeOllama

    fake = FakeOllama()
    fake.extraction = {"entities": [{"name": "레벨", "type": "게임시스템"}], "relationships": []}
    fake.start()
    try:
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["two"], tag_prompt="v1")
        n = len(fake.chat_calls)
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2", reuse_step1=True)
        new = fake.chat_calls[n:]
        tag_calls = [c for c in new if c["messages"][0]["content"].startswith(TAG_LINK_MARK)]
        assert len(new) == 1 + 2 and len(tag_calls) == 2  # 데움 1 + 청크마다 2단계 1(1단계 다시 안 부름)
        assert all('"subject"' in c["messages"][0]["content"] for c in tag_calls)
        rows = [r for r in ab._load_rows(tmp_path / "rows.jsonl") if r["combo"] == "m think=off steps=two tag=v2"]
        assert len(rows) == 2 and all(r["step1Reused"] and r["tagPrompt"] == "v2" for r in rows)
        _, summaries, _ = ab.report(tmp_path, 2)
        st = summaries["m think=off steps=two tag=v2"]["steps"]
        assert st["added"] == 2 and st["why"]["subject"] == 0  # 가짜 답 subject = 물은 개념이라 v2에서도 씀
        assert summaries["m think=off steps=two"]["steps"]["added"] == 2
        fake.tag_content = lambda t, concept: json.dumps({"tags": [
            {"label": "확률형 강화", "confidence": 0.9, "evidence": t[:4], "subject": "다른 개념"}]}, ensure_ascii=False)
        ab.run_ab(["m"], [False], 2, tmp_path / "b", base=fake.url, steps=["two"], tag_prompt="v1")
        ab.run_ab(["m"], [False], 2, tmp_path / "b", base=fake.url, steps=["two"], reuse_step1=True)  # 기본 v2
        _, summaries, _ = ab.report(tmp_path / "b", 2)
        assert summaries["m think=off steps=two tag=v2"]["steps"]["why"]["subject"] == 2  # 다른 대상이면 버림
        assert summaries["m think=off steps=two"]["steps"]["added"] == 2  # v1은 subject를 보지 않음
    finally:
        fake.stop()


def test_run_ab_two_steps_stops_without_row_when_mac_drops_in_step2(tmp_path):
    from tests.test_extract_worker import FakeOllama

    fake = FakeOllama()
    fake.start()
    try:
        fake.extraction = {"entities": [{"name": "레벨", "type": "게임시스템"}], "relationships": []}
        fake.die_on_call = 3  # 데움 1 → 1단계 1 → 2단계에서 끊김
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["two"])
        assert ab._load_rows(tmp_path / "rows.jsonl") == []
    finally:
        fake.stop()


# ── 1단계 태그 관계 처리(T-238) ─────────────────────────


def test_combo_key_step1_tags_suffix():
    assert ab.combo_key("m", False, steps="two", tag_prompt="v2") == "m think=off steps=two tag=v2"  # keep은 그대로
    assert ab.combo_key("m", False, steps="two", tag_prompt="v2", step1_tags="verify") == "m think=off steps=two tag=v2 s1=verify"
    assert ab.combo_key("m", False, steps="two", step1_tags="drop") == "m think=off steps=two s1=drop"
    assert ab.combo_key("m", False, steps="two", tag_prompt="v2", step1_tags="verify-all",
                        verify_prompt="v2") == "m think=off steps=two tag=v2 s1=verify-all vp=v2"
    assert ab.combo_key("m", False, steps="two", step1_tags="drop", verify_prompt="v2") == "m think=off steps=two s1=drop"
    assert ab.combo_key("m", False, steps="two", verify_prompt="v2") == "m think=off steps=two"  # keep엔 확인 없음


def test_apply_steps_step1_tags_verify_and_drop(vocab, graph):
    text = "몬스터파크는 하루 7회까지 클리어 가능. 버닝 단계가 높을수록 경험치 증가."
    ents = [{"name": "몬스터파크", "type": "게임시스템"}, {"name": "버닝 필드", "type": "게임시스템"}]
    rels = [{"source": "몬스터파크", "target": "기간당 한도", "description": "하루 7회"},
            {"source": "버닝 필드", "target": "기간당 한도", "description": "하루"}]
    row = {**_two_row([], ents=ents), "relationshipsRaw": rels, "tagPrompt": "v2"}
    _, out, info = ab.apply_steps(row, text, vocab, graph)
    assert len(out) == 2 and "step1Kept" not in info  # keep(줄에 step1Tags 없음)
    _, out, info = ab.apply_steps({**row, "step1Tags": "drop"}, text, vocab, graph)
    assert out == [] and (info["step1Pairs"], info["step1Kept"]) == (2, 0)
    verify = [
        {"entity": "몬스터파크", "label": "기간당 한도", "seconds": 1.0,
         "content": json.dumps({"ok": True, "confidence": 0.95, "evidence": "하루 7회까지", "subject": "몬스터파크"},
                               ensure_ascii=False)},
        {"entity": "버닝 필드", "label": "기간당 한도", "seconds": 1.0,
         "content": json.dumps({"ok": True, "confidence": 0.95, "evidence": "하루 7회까지", "subject": "몬스터파크"},
                               ensure_ascii=False)},  # 다른 개념 이야기
    ]
    _, out, info = ab.apply_steps({**row, "step1Tags": "verify", "step1Verify": verify}, text, vocab, graph)
    assert out == rels[:1] and (info["step1Pairs"], info["step1Kept"]) == (2, 1)
    verify[0] = {**verify[0], "content": "", "error": "ReadTimeout"}  # 확인 실패한 짝도 버림
    _, out, _ = ab.apply_steps({**row, "step1Tags": "verify", "step1Verify": verify}, text, vocab, graph)
    assert out == []


def test_run_ab_step1_tags_verify_reuses_keep_rows_and_drop_needs_no_model(tmp_path):
    """--step1-tags verify --reuse-step1: 같은 2단계 판본 keep 줄을 통째로 다시 쓰고 확인 호출만. drop은 모델 호출 없음."""
    from tests.test_extract_worker import FakeOllama

    fake = FakeOllama()
    text0 = json.loads(ab.FIXTURE.read_text(encoding="utf-8"))["chunks"][0]["text"]
    fake.extraction = {"entities": [{"name": "레벨", "type": "게임시스템"}],
                       "relationships": [{"source": "레벨", "target": "단계적 해금", "description": "레벨 단계"}]}
    fake.tag_content = lambda t, concept: json.dumps({"tags": []})
    fake.start()
    try:
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2")
        n = len(fake.chat_calls)
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2",
                  step1_tags="drop", reuse_step1=True)
        assert len(fake.chat_calls) == n  # 데움도 없음
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2",
                  step1_tags="verify", reuse_step1=True)
        new = fake.chat_calls[n:]
        verify = [c for c in new if c["messages"][0]["content"].startswith(TAG_VERIFY_MARK)]
        assert len(new) == 1 + 2 and len(verify) == 2  # 데움 1 + 청크마다 확인 1(1·2단계 다시 안 부름)
        assert "[개념] 레벨\n[구조] 단계적 해금" in verify[0]["messages"][1]["content"]
        rows = {r["combo"]: r for r in ab._load_rows(tmp_path / "rows.jsonl")}
        v = rows["m think=off steps=two tag=v2 s1=verify vp=v2"]
        assert v["step1Tags"] == "verify" and v["tagPrompt"] == "v2" and len(v["step1Verify"]) == 1
        assert v["verifyPrompt"] == "v2" and "[개념]의 일부" in verify[0]["messages"][0]["content"]  # 기본 확인 판본 v2
        assert rows["m think=off steps=two tag=v2 s1=drop"]["step1Tags"] == "drop"
        _, summaries, _ = ab.report(tmp_path, 2)
        # 가짜 확인 답의 근거(앞 12자)가 원문에 있고 subject = 개념 → verify는 keep과 같고, drop은 연결 없음
        assert summaries["m think=off steps=two tag=v2 s1=verify vp=v2"]["linkedSystems"] == 2
        assert summaries["m think=off steps=two tag=v2"]["linkedSystems"] == 2
        assert summaries["m think=off steps=two tag=v2 s1=drop"]["linkedSystems"] == 0
        assert text0  # 고정본 첫 청크를 썼다
    finally:
        fake.stop()


def test_main_rejects_unknown_step1_tags(tmp_path):
    with pytest.raises(SystemExit):
        ab.main(["--step1-tags", "all", "--out", str(tmp_path)])
    with pytest.raises(SystemExit):
        ab.main(["--step1-tags", "verify", "--verify-prompt", "v9", "--out", str(tmp_path)])


def test_holdout_fixture_is_separate_from_tuning_fixture():
    """홀드아웃(T-238): 가이드 20개 첫 청크, 규칙 고를 때 쓴 고정본과 청크가 겹치지 않는다."""
    hold = json.loads(ab.HOLDOUT_FIXTURE.read_text(encoding="utf-8"))["chunks"]
    tune = {c["id"] for c in json.loads(ab.FIXTURE.read_text(encoding="utf-8"))["chunks"]}
    assert len(hold) == 20 and [c["id"] for c in hold] == [f"guide-{i}-0" for i in ab.HOLDOUT_GUIDE_IDS]
    assert not tune & {c["id"] for c in hold} and all(0 < len(c["text"]) <= 1200 for c in hold)


def test_apply_steps_verify_all_filters_step2_links(vocab, graph):
    text = "몬스터파크는 하루 7회까지 클리어 가능. 버닝 단계가 높을수록 경험치 증가."
    step2 = [{"entity": "몬스터파크", "seconds": 1.0, "content": json.dumps({"tags": [
        {"label": "기간당 한도", "confidence": 0.9, "evidence": "하루 7회까지", "subject": "몬스터파크"},
        {"label": "최소 요구 조건", "confidence": 0.9, "evidence": "클리어 가능", "subject": "몬스터파크"}]},
        ensure_ascii=False)}]
    row = {**_two_row(step2, ents=[{"name": "몬스터파크", "type": "게임시스템"}]), "tagPrompt": "v2",
           "step1Tags": "verify-all", "step1Verify": [],
           "step2Verify": [{"entity": "몬스터파크", "label": "기간당 한도", "seconds": 1.0, "content": json.dumps(
               {"ok": True, "confidence": 0.9, "evidence": "하루 7회까지", "subject": "몬스터파크"}, ensure_ascii=False)},
               {"entity": "몬스터파크", "label": "최소 요구 조건", "seconds": 1.0, "content": '{"ok": false}'}]}
    _, rels, info = ab.apply_steps(row, text, vocab, graph)
    assert [r["target"] for r in rels] == ["기간당 한도"] and info["why"]["verify"] == 1
    assert info["links"] == [["몬스터파크", "기간당 한도"]]
    assert "·1 |" in ab.format_step_table({"k": ab.summarize_steps([{**row, "chunk": "c", "metrics": {"entities": 1}, "step2Info": info}])})


def test_run_ab_verify_all_reuses_verify_rows(tmp_path):
    """verify-all --reuse-step1: verify 줄의 1단계 확인을 다시 쓰고, 2단계 연결 중 1단계에서 확인 안 한 짝만 부른다."""
    from tests.test_extract_worker import FakeOllama

    fake = FakeOllama()
    fake.extraction = {"entities": [{"name": "레벨", "type": "게임시스템"}],
                       "relationships": [{"source": "레벨", "target": "확률형 강화", "description": "확률"}]}
    fake.start()  # 2단계 기본 답 = 확률형 강화(1단계와 같은 짝) → 1단계 확인을 다시 씀
    try:
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2")
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2",
                  step1_tags="verify", reuse_step1=True)
        n = len(fake.chat_calls)
        ab.run_ab(["m"], [False], 2, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2",
                  step1_tags="verify-all", reuse_step1=True)
        new = fake.chat_calls[n:]
        assert len(new) == 1  # 데움만(1단계 확인 재사용, 2단계 짝은 이미 확인됨)
        rows = {r["combo"]: r for r in ab._load_rows(tmp_path / "rows.jsonl")}
        v = rows["m think=off steps=two tag=v2 s1=verify-all vp=v2"]
        assert v["step1Tags"] == "verify-all" and len(v["step1Verify"]) == 1 and v["step2Verify"] == []
        _, summaries, _ = ab.report(tmp_path, 2)
        assert summaries["m think=off steps=two tag=v2 s1=verify-all vp=v2"]["linkedSystems"] == 2
    finally:
        fake.stop()


# ── T-240: 넓힌 개념 범위·subject 엄격·두 호출 일치·확인 v3 ─────────────


def test_combo_key_types_suffix():
    assert ab.combo_key("m", False, steps="two", tag_prompt="v2", types="wide") == "m think=off steps=two tag=v2 types=wide"
    assert ab.combo_key("m", False, steps="two", tag_prompt="v2", step1_tags="verify-all", verify_prompt="v3",
                        types="wide") == "m think=off steps=two tag=v2 types=wide s1=verify-all vp=v3"
    assert ab.combo_key("m", False, steps="two", tag_prompt="v2") == "m think=off steps=two tag=v2"  # system은 그대로
    assert ab.combo_key("m", False, types="wide") == "m think=off"  # 한 단계엔 2단계가 없다


def test_apply_steps_agree_keeps_pairs_both_steps_made(vocab, graph):
    """agree(T-240): verify-all에서 1단계 관계와 2단계 연결이 같은 짝은 확인에서 떨어져도 남긴다."""
    text = "몬스터파크는 하루 7회까지 클리어 가능. 레벨 105 이상만 입장."
    step2 = [{"entity": "몬스터파크", "seconds": 1.0, "content": json.dumps({"tags": [
        {"label": "기간당 한도", "confidence": 0.9, "evidence": "하루 7회까지", "subject": "몬스터파크"},
        {"label": "최소 요구 조건", "confidence": 0.9, "evidence": "레벨 105 이상만", "subject": "몬스터파크"}]},
        ensure_ascii=False)}]
    no = '{"ok": false, "confidence": 0.1, "evidence": "", "subject": ""}'
    row = {**_two_row(step2, ents=[{"name": "몬스터파크", "type": "게임시스템"}]), "tagPrompt": "v2",
           "relationshipsRaw": [{"source": "몬스터파크", "target": "기간당 한도", "description": "하루"},
                                {"source": "몬스터파크", "target": "단계적 해금", "description": "레벨"}],
           "step1Tags": "verify-all",
           "step1Verify": [{"entity": "몬스터파크", "label": "기간당 한도", "content": no},
                           {"entity": "몬스터파크", "label": "단계적 해금", "content": no}],
           "step2Verify": [{"entity": "몬스터파크", "label": "최소 요구 조건", "content": no}]}
    _, rels, _ = ab.apply_steps(row, text, vocab, graph)
    assert [r["target"] for r in rels if r.get("source") == "몬스터파크"] == []  # 확인 모두 탈락
    _, rels, info = ab.apply_steps(row, text, vocab, graph, agree=True)
    assert sorted(r["target"] for r in rels) == ["기간당 한도", "기간당 한도"]  # 1단계 관계 + 2단계 연결(같은 짝)
    assert info["links"] == [["몬스터파크", "기간당 한도"]]
    assert ab.step2_pairs(row, text, vocab, graph) == [("몬스터파크", "기간당 한도"), ("몬스터파크", "최소 요구 조건")]


def test_run_two_wide_reuses_cached_step2_answers(vocab):
    async def chat(text):
        raise AssertionError("1단계를 다시 불렀어요")

    asked = []

    async def tag_chat(user):
        asked.append(user)
        return {"message": {"content": '{"tags": []}'}}

    text = "몬스터파크\n무릉도장은 하루 1회 입장 가능."
    prev = {"entitiesRaw": [{"name": "몬스터파크", "type": "게임시스템"}, {"name": "무릉도장", "type": "지역"}],
            "relationshipsRaw": [], "content": "{}", "step1Seconds": 100.0}
    cache = {"몬스터파크": {"entity": "몬스터파크", "content": '{"tags": []}', "seconds": 20.0}}
    r = ab.run_two(chat, tag_chat, text, vocab, step1=prev, types="wide", step2_cache=cache)
    assert len(asked) == 1 and "[개념] 무릉도장 (지역)" in asked[0]  # 넓힌 개념만 새로
    assert [c["entity"] for c in r["step2"]] == ["몬스터파크", "무릉도장"] and r["step2"][0]["reused"] is True
    assert r["step2Seconds"] >= 20.0


def test_run_ab_wide_reuses_system_rows_and_verify_answers(tmp_path):
    """--tag-types wide --reuse-step1: keep 줄은 system keep 줄의 1단계·게임시스템 2단계를 다시 쓰고 넓힌 개념만 묻는다.
    verify-all은 같은 확인 판본으로 이미 한 짝을 다시 묻지 않는다."""
    from tests.test_extract_worker import FakeOllama

    fake = FakeOllama()
    fake.extraction = {"entities": [{"name": "레벨", "type": "게임시스템"}, {"name": "메이플", "type": "지역"}],
                       "relationships": [{"source": "레벨", "target": "확률형 강화", "description": "확률"}]}
    fake.start()
    try:
        ab.run_ab(["m"], [False], 1, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2")
        ab.run_ab(["m"], [False], 1, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2",
                  step1_tags="verify-all", reuse_step1=True)
        n = len(fake.chat_calls)
        ab.run_ab(["m"], [False], 1, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2", types="wide",
                  reuse_step1=True)
        new = fake.chat_calls[n:]
        text0 = json.loads(ab.FIXTURE.read_text(encoding="utf-8"))["chunks"][0]["text"]
        from app.extract import rule_mention
        assert len(new) == 1 + int(rule_mention(text0, "메이플"))  # 데움 + (규칙처럼 쓰였으면) 메이플 2단계
        n = len(fake.chat_calls)
        ab.run_ab(["m"], [False], 1, tmp_path, base=fake.url, steps=["two"], tag_prompt="v2", types="wide",
                  step1_tags="verify-all", reuse_step1=True)
        rows = {r["combo"]: r for r in ab._load_rows(tmp_path / "rows.jsonl")}
        w = rows["m think=off steps=two tag=v2 types=wide s1=verify-all vp=v2"]
        assert w["tagTypes"] == "wide" and w["step1Verify"][0].get("reused") is True  # 레벨 → 확률형 강화는 이미 확인
        verify_calls = [c for c in fake.chat_calls[n:] if c["messages"][0]["content"].startswith(TAG_VERIFY_MARK)]
        assert len(verify_calls) == len([x for x in w["step1Verify"] + w["step2Verify"] if not x.get("reused")])
    finally:
        fake.stop()


def test_main_rejects_unknown_tag_types_and_subject_match(tmp_path):
    with pytest.raises(SystemExit):
        ab.main(["--tag-types", "all", "--out", str(tmp_path)])
    with pytest.raises(SystemExit):
        ab.main(["--report-only", "--subject-match", "loose", "--out", str(tmp_path)])


# --- 관문 분모: 규칙을 말하는 게임시스템 손 표시(T-242) ---

def _rules(*entries):
    return [{"system": s, "names": {ab._rule_key(n) for n in [s, *aliases]}, "tags": {ab._flat(t) for t in tags}}
            for s, aliases, tags in entries]


def test_rule_matches_loose_is_t242_containment():
    e = _rules(("메소마켓", ["메소 마켓"], ["기간당 한도"]))[0]
    assert ab.rule_matches("메소마켓", e, "loose") and ab.rule_matches("메소 마켓 거래", e, "loose")
    assert ab.rule_matches("마켓", e, "loose")  # 한쪽이 다른 쪽을 포함(표시 파일 matching 그대로)
    assert not ab.rule_matches("메이플 옥션", e, "loose") and not ab.rule_matches("", e, "loose")


def test_rule_matches_strict_exact_or_whole_word_containment():
    """T-246 엄격 규칙: 같은 이름·별칭 완전 일치, 또는 추출 이름 안에 표시 이름이 낱말 단위로 이어서 들 때만."""
    lv = _rules(("레벨 차이 보정", ["레벨 차이"], ["최소 요구 조건"]))[0]
    assert ab.rule_matches("레벨 차이 보정", lv) and ab.rule_matches("레벨차이보정", lv)  # 공백 무시 완전 일치
    assert ab.rule_matches("레벨 차이", lv) and ab.rule_matches("레벨  차이", lv)  # 별칭 완전 일치
    assert not ab.rule_matches("레벨", lv)  # 추출 이름이 표시 이름의 일부일 뿐(T-246 줄 예시)
    assert ab.rule_matches("레벨 차이 보정 시스템", lv)  # 표시 이름이 낱말 단위로 들어 있음
    boss = _rules(("보스 파티 모집", ["보스"], ["최소 요구 조건"]))[0]
    assert ab.rule_matches("보스", boss)  # 별칭과 완전 일치
    assert not ab.rule_matches("주간 보스", boss)  # 별칭은 포함으로 맞추지 않음(T-246 줄 예시)
    assert not ab.rule_matches("보스 파티", boss)  # 표시 이름보다 짧은 쪽
    mm = _rules(("메소", [], ["기간당 한도"]))[0]
    assert not ab.rule_matches("메소마켓", mm)  # 낱말 경계 안의 부분 문자열은 아님
    assert ab.rule_matches("메소 마켓", mm) and ab.rule_matches("메소·마켓", mm)  # 낱말로 들어 있음
    assert not ab.rule_matches("", mm) and not ab.rule_matches("메이플 옥션", mm)
    hexa = _rules(("HEXA 코어", [], ["확률형 강화"]))[0]
    assert ab.rule_matches("hexa 코어 강화", hexa) and not ab.rule_matches("HEXA", hexa)


def test_rule_matches_mode_from_loaded_entry(tmp_path):
    """load_rule_systems(name_match=...)가 항목에 맞추기 방식을 담고, 기본은 strict."""
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"fixture": [{"chunkId": "a", "system": "레벨 차이 보정", "aliases": [], "tags": ["x"]}]},
                            ensure_ascii=False), encoding="utf-8")
    assert ab.DEFAULT_NAME_MATCH == "strict"
    assert not ab.rule_matches("레벨", ab.load_rule_systems(p)["a"][0])
    assert ab.rule_matches("레벨", ab.load_rule_systems(p, name_match="loose")["a"][0])


def test_rule_metrics_counts_correct_and_pair_recall():
    rules = _rules(("스타포스", ["스타포스 강화"], ["확률형 강화", "보유 자산 손실 위험"]),
                   ("버닝 필드", [], ["한시적 배율 효과"]),
                   ("파티", [], ["최소 요구 조건"]))
    pairs = [("스타포스 강화", "확률형 강화"), ("버닝 필드", "기간당 한도")]
    judged = {pairs[0]: True, pairs[1]: False}
    m = ab.rule_metrics(pairs, judged, rules, ["스타포스 강화", "버닝 필드", "레벨"])
    assert m["ruleSystems"] == 3 and m["ruleMatched"] == 2 and m["ruleCorrect"] == 1
    assert m["rulePairs"] == 4 and m["rulePairHits"] == 1
    assert m["ruleHits"] == [["스타포스", ["확률형강화"]]]


def test_load_rule_systems_maps_tag_ids_and_merges_sets(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"fixture": [{"chunkId": "a", "system": "메소마켓", "aliases": ["메소 마켓"], "tags": ["periodic_cap"]}],
                             "holdout": [{"chunkId": "b", "system": "룬", "aliases": [], "tags": ["cooldown"]}]},
                            ensure_ascii=False), encoding="utf-8")
    graph = {"tags": [{"id": "periodic_cap", "label": "기간당 한도"}, {"id": "cooldown", "label": "재사용 대기"}]}
    r = ab.load_rule_systems(p, graph)
    assert set(r) == {"a", "b"} and r["a"][0]["tags"] == {"기간당한도"} and r["a"][0]["names"] == {"메소마켓"}
    assert r["a"][0]["match"] == "strict"
    assert ab.load_rule_systems(tmp_path / "없음.json") == {}


def test_rule_systems_fixture_is_well_formed():
    """손 표시 파일(T-242): 블라인드 표시라는 머리말, 청크는 고정본·홀드아웃에 있고 태그는 통제 어휘 id."""
    data = json.loads(ab.RULE_SYSTEMS.read_text(encoding="utf-8"))
    assert data["blind"] is True and "matching" in data and "criteria" in data
    tag_ids = {t["id"] for t in json.loads((ab.SERVER_DIR.parent / "extension" / "data" / "common" / "tags.json")
                                          .read_text(encoding="utf-8"))["tags"]}
    for key, fx in (("fixture", ab.FIXTURE), ("holdout", ab.HOLDOUT_FIXTURE)):
        chunks = {c["id"] for c in json.loads(fx.read_text(encoding="utf-8"))["chunks"]}
        assert data[key] and all(x["chunkId"] in chunks and x["tags"] and set(x["tags"]) <= tag_ids for x in data[key])


def test_gate_with_rule_denominator():
    """--gate-denominator rule: 맞는 연결률·청크를 손 표시 기준으로. 문턱 70%·80%와 정밀도 조건은 같다."""
    base = ab.summarize([_row(10, 3, correct_sys=3)] * 20)  # 뽑은 시스템 기준 30%
    assert ab.gate_misses(base) == ["맞는 연결"]
    rows = [_row(10, 3, correct_sys=3) for _ in range(20)]
    rows = [{**r, "metrics": {**r["metrics"], "ruleSystems": 2, "ruleCorrect": 2 if i < 14 else 1}}
            for i, r in enumerate(rows)]
    s = ab.summarize(rows)
    assert s["ruleSystems"] == 40 and s["ruleCorrect"] == 34 and s["ruleLinkRate"] == pytest.approx(0.85)
    assert s["ruleChunks"] == 20 and s["ruleChunkRate"] == 1.0
    assert ab.passes(s, "rule") and not ab.passes(s, "system")
    # 정밀도는 분모와 상관없이 관문
    bad = ab.summarize([{**r, "metrics": {**r["metrics"], "pairBad": 5}} for r in rows])
    assert ab.gate_misses(bad, "rule") == ["정밀도"]
    # 표시 시스템이 없는 청크는 규칙 청크 분모에서 빠진다
    rows2 = [{**r, "metrics": {**r["metrics"], "ruleSystems": 0, "ruleCorrect": 0}} if i < 5 else r
             for i, r in enumerate(rows)]
    s2 = ab.summarize(rows2)
    assert s2["ruleChunks"] == 15 and s2["ruleChunkRate"] == 1.0
    with pytest.raises(ValueError):
        ab.gate_misses(s, "없음")
    assert ab.choose_default({"a": s, "b": base}, "rule") == "a" and ab.choose_default({"a": s, "b": base}) is None


def test_combo_key_retype_suffix():
    # T-245: retype 켬만 접미사, 끔은 이전 키 그대로
    assert ab.combo_key("m", False, steps="two", tag_prompt="v3", step1_tags="verify-all", verify_prompt="v2",
                        types="wide", retype=True) == "m think=off steps=two tag=v3 types=wide retype=on s1=verify-all vp=v2"
    assert ab.combo_key("m", False, steps="two", tag_prompt="v2", types="wide") == "m think=off steps=two tag=v2 types=wide"


def test_run_two_retype_asks_mistyped_concept_and_apply_steps_counts_it(vocab, graph):
    """retype(T-245): 글에 있는 목록 밖 추상구조("파티")를 게임시스템으로 바꿔 2단계로 묻고, 표 계산도 같은 엔티티로 센다."""
    async def chat(text):
        raise AssertionError("1단계를 다시 불렀어요")

    asked = []
    ans = json.dumps({"tags": [{"label": "최소 요구 조건", "confidence": 0.9, "evidence": "레벨 10이상이 되면 파티 생성",
                                "subject": "파티"}]}, ensure_ascii=False)

    async def tag_chat(user):
        asked.append(user)
        return {"message": {"content": ans}}

    text = "레벨 10이상이 되면 파티 생성 혹은 파티장 양도로 파티장이 되어 파티를 이끌 수 있습니다."
    prev = {"entitiesRaw": [{"name": "파티", "type": "추상구조"}], "relationshipsRaw": [], "content": "{}",
            "step1Seconds": 100.0}
    off = ab.run_two(chat, tag_chat, text, vocab, step1=prev)
    assert off["step2"] == [] and not asked and "retype" not in off
    r = ab.run_two(chat, tag_chat, text, vocab, step1=prev, retype=True)
    assert [c["entity"] for c in r["step2"]] == ["파티"] and r["retype"] is True
    row = {**r, "steps": "two", "tagPrompt": "v2", "prompt": "v1"}
    ents, rels, info = ab.apply_steps(row, text, vocab, graph)
    m = ab.chunk_metrics(text, ents, rels, vocab)
    assert m["gameSystems"] == 1 and m["linkedSystems"] == 1 and info["links"] == [["파티", "최소 요구 조건"]]
    ents, rels, _ = ab.apply_steps({**row, "retype": False}, text, vocab, graph)
    assert ab.chunk_metrics(text, ents, rels, vocab)["gameSystems"] == 0  # 끄면 1단계 유형 그대로(목록 밖이라 버림)


class _NoSampler:
    ps_max = rss_max = 0

    def __init__(self, *a):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def test_run_ab_verify_prompt_change_reuses_both_steps(tmp_path, monkeypatch, vocab, graph):
    """T-245: 확인 판본만 바꾸면 같은 2단계 판본·범위·retype의 다른 확인 줄에서 1·2단계 원본을 다시 쓰고 확인만 새로 부른다."""
    text = "레벨 10이상이 되면 파티 생성 가능."
    old = {"combo": "x", "model": "m", "think": False, "prompt": "v1", "steps": "two", "chunk": "c1", "tagPrompt": "v3",
           "tagTypes": "wide", "retype": True, "step1Tags": "verify-all", "verifyPrompt": "v2",
           "entitiesRaw": [{"name": "파티", "type": "추상구조"}], "relationshipsRaw": [], "content": "{}",
           "step1Seconds": 10.0, "step2Seconds": 5.0, "seconds": 20.0, "verifySeconds": 5.0,
           "step2": [{"entity": "파티", "content": json.dumps({"tags": [{"label": "최소 요구 조건", "confidence": 0.9,
                      "evidence": "레벨 10이상이 되면 파티 생성", "subject": "파티"}]}, ensure_ascii=False)}],
           "step1Verify": [], "step2Verify": [{"entity": "파티", "label": "최소 요구 조건", "content": '{"ok": false}'}]}
    (tmp_path / "rows.jsonl").write_text(json.dumps(old, ensure_ascii=False) + "\n", encoding="utf-8")
    fixture = tmp_path / "fx.json"
    fixture.write_text(json.dumps({"chunks": [{"id": "c1", "text": text}]}, ensure_ascii=False), encoding="utf-8")
    calls = {"tag": 0, "verify": 0}

    def fake_chat(base, model, system, think):
        assert base == "http://fake"  # 줄 변수가 base를 가리면 안 된다
        async def chat(user):
            if system.startswith("[태그 연결]"):
                calls["tag"] += 1
                return {"message": {"content": '{"tags": []}'}}
            if "[태그 확인]" in system:
                calls["verify"] += 1
                return {"message": {"content": '{"evidence": "레벨 10이상이 되면 파티 생성", "subject": "파티", "ok": true, "confidence": 0.9}'}}
            return {"message": {"content": '{"entities": [], "relationships": []}'}}
        return chat

    import app.extract_worker as worker
    monkeypatch.setattr(worker, "make_ollama_chat", fake_chat)
    monkeypatch.setattr(ab, "unload", lambda *a, **k: None)
    monkeypatch.setattr(ab, "MemorySampler", _NoSampler)
    ab.run_ab(["m"], [False], 1, tmp_path, base="http://fake", steps=["two"], tag_prompt="v3", reuse_step1=True, step1_tags="verify-all",
              fixture=fixture, verify_prompt="v3", types="wide", retype=True)
    rows = [json.loads(l) for l in (tmp_path / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    new = rows[-1]
    assert new["combo"] == "m think=off steps=two tag=v3 types=wide retype=on s1=verify-all vp=v3"
    assert calls["tag"] == 0 and calls["verify"] == 1 and new["verifyPrompt"] == "v3"
    assert new["step2"] == old["step2"] and [c["entity"] for c in new["step2Verify"]] == ["파티"]
    assert new["seconds"] < 20.0 + 5.0  # 이전 확인 시간을 두 번 세지 않음


# --- T-246: 놓친 게임시스템 다시 묻기(glean), 개념이 나온 줄 단서(lines) ---

def test_combo_key_glean_lines_suffix():
    assert ab.combo_key("m", False, steps="two", tag_prompt="v2", step1_tags="verify-all", verify_prompt="v2",
                        glean=True, lines=True) == "m think=off steps=two tag=v2 glean=on lines=on s1=verify-all vp=v2"
    assert ab.combo_key("m", False, steps="two", tag_prompt="v2", step1_tags="verify-all", verify_prompt="v2") == \
        "m think=off steps=two tag=v2 s1=verify-all vp=v2"


_DG_TEXT = "데일리 기프트 개편\n■ 데일리 기프트의 완료 보상이 변경됩니다.\n- 출석 21일차가 쌓이면 메이플 실버 주화 5개\n퀵패스 추가"
_DG_GLEAN = json.dumps({"systems": [{"name": "데일리 기프트", "evidence": "출석 21일차가 쌓이면 메이플 실버 주화 5개"},
                                    {"name": "지어낸 시스템", "evidence": "퀵패스 추가"}]}, ensure_ascii=False)


def test_run_two_glean_asks_added_system_and_apply_steps_counts_it(vocab, graph):
    async def chat(text):
        raise AssertionError("1단계를 다시 불렀어요")

    asked, gleaned = [], []

    async def glean_chat(user):
        gleaned.append(user)
        return {"message": {"content": _DG_GLEAN}}

    async def tag_chat(user):
        asked.append(user)
        return {"message": {"content": json.dumps({"tags": [{"label": "꾸준한 누적 성장", "confidence": 0.9,
                "evidence": "출석 21일차가 쌓이면", "subject": "데일리 기프트"}]}, ensure_ascii=False)}}

    prev = {"entitiesRaw": [{"name": "퀵패스", "type": "게임시스템"}], "relationshipsRaw": [], "content": "{}",
            "step1Seconds": 100.0}
    cache = {"퀵패스": {"entity": "퀵패스", "content": '{"tags": []}', "seconds": 3.0}}
    r = ab.run_two(chat, tag_chat, _DG_TEXT, vocab, step1=prev, step2_cache=cache, glean_chat=glean_chat)
    assert len(gleaned) == 1 and "[이미 뽑은 개념]\n퀵패스" in gleaned[0] and r["glean"]["content"] == _DG_GLEAN
    assert [c["entity"] for c in r["step2"]] == ["퀵패스", "데일리 기프트"] and len(asked) == 1  # 퀵패스는 이전 응답
    row = {**r, "steps": "two", "tagPrompt": "v2", "prompt": "v1"}
    ents, rels, info = ab.apply_steps(row, _DG_TEXT, vocab, graph)
    assert info["links"] == [["데일리 기프트", "꾸준한 누적 성장"]]
    assert ab.chunk_metrics(_DG_TEXT, ents, rels, vocab)["gameSystems"] == 2
    ents, _, _ = ab.apply_steps({k: v for k, v in row.items() if k != "glean"}, _DG_TEXT, vocab, graph)
    assert "데일리 기프트" not in [e.get("name") for e in ents]
    bad = ab.apply_steps({**row, "glean": {"content": "JSON 아님"}}, _DG_TEXT, vocab, graph)
    assert "데일리 기프트" not in [e.get("name") for e in bad[0]]


def test_run_two_name_lines_adds_hint(vocab):
    async def chat(text):
        raise AssertionError("1단계를 다시 불렀어요")

    asked = []

    async def tag_chat(user):
        asked.append(user)
        return {"message": {"content": '{"tags": []}'}}

    prev = {"entitiesRaw": [{"name": "퀵패스", "type": "게임시스템"}], "relationshipsRaw": [], "content": "{}"}
    off = ab.run_two(chat, tag_chat, _DG_TEXT, vocab, step1=prev)
    on = ab.run_two(chat, tag_chat, _DG_TEXT, vocab, step1=prev, lines=True)
    assert "[개념이 나온 줄]" not in asked[0] and asked[1].endswith("퀵패스 추가")
    assert "nameLines" not in off and on["nameLines"] is True


def test_run_ab_glean_reuses_step1_and_step2(tmp_path, monkeypatch, vocab, graph):
    """glean --reuse-step1: glean 끔 줄의 1단계 원본·2단계 응답을 다시 쓰고, 다시 묻기와 새 개념 2단계·확인만 부른다."""
    old = {"combo": "m think=off steps=two tag=v2 s1=verify-all vp=v2", "model": "m", "think": False, "prompt": "v1",
           "steps": "two", "chunk": "c1", "tagPrompt": "v2", "tagTypes": "system", "step1Tags": "verify-all",
           "verifyPrompt": "v2", "entitiesRaw": [{"name": "퀵패스", "type": "게임시스템"}], "relationshipsRaw": [],
           "content": "{}", "step1Seconds": 10.0, "step2Seconds": 5.0, "seconds": 15.0,
           "step2": [{"entity": "퀵패스", "content": '{"tags": []}', "seconds": 5.0}], "step1Verify": [], "step2Verify": []}
    (tmp_path / "rows.jsonl").write_text(json.dumps(old, ensure_ascii=False) + "\n", encoding="utf-8")
    fixture = tmp_path / "fx.json"
    fixture.write_text(json.dumps({"chunks": [{"id": "c1", "text": _DG_TEXT}]}, ensure_ascii=False), encoding="utf-8")
    calls = {"step1": 0, "glean": 0, "tag": [], "verify": 0}

    def fake_chat(base, model, system, think):
        async def chat(user):
            if system.startswith("[빠진 게임시스템]"):
                calls["glean"] += 1
                return {"message": {"content": _DG_GLEAN}}
            if system.startswith("[태그 연결]"):
                calls["tag"].append(user)
                return {"message": {"content": json.dumps({"tags": [{"label": "꾸준한 누적 성장", "confidence": 0.9,
                        "evidence": "출석 21일차가 쌓이면", "subject": "데일리 기프트"}]}, ensure_ascii=False)}}
            if "[태그 확인]" in system:
                calls["verify"] += 1
                return {"message": {"content": '{"evidence": "출석 21일차가 쌓이면", "subject": "데일리 기프트", "ok": true, "confidence": 0.9}'}}
            if not user.startswith("메소는"):  # 데우기 말고 1단계
                calls["step1"] += 1
            return {"message": {"content": '{"entities": [], "relationships": []}'}}
        return chat

    import app.extract_worker as worker
    monkeypatch.setattr(worker, "make_ollama_chat", fake_chat)
    monkeypatch.setattr(ab, "unload", lambda *a, **k: None)
    monkeypatch.setattr(ab, "MemorySampler", _NoSampler)
    ab.run_ab(["m"], [False], 1, tmp_path, base="http://fake", steps=["two"], tag_prompt="v2", reuse_step1=True,
              step1_tags="verify-all", fixture=fixture, verify_prompt="v2", glean=True)
    new = [json.loads(l) for l in (tmp_path / "rows.jsonl").read_text(encoding="utf-8").splitlines()][-1]
    assert new["combo"] == "m think=off steps=two tag=v2 glean=on s1=verify-all vp=v2"
    assert calls["step1"] == 0 and calls["glean"] == 1 and calls["verify"] == 1
    assert len(calls["tag"]) == 1 and "[개념] 데일리 기프트" in calls["tag"][0]
    ents, rels, info = ab.apply_steps(new, _DG_TEXT, vocab, graph)
    assert info["links"] == [["데일리 기프트", "꾸준한 누적 성장"]]
