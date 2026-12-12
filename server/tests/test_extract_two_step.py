"""2단계 추출(T-233) 순수 함수: 예시 베낌 거름, 태그 연결 프롬프트·대상·응답 읽기·고르기·더하기. 네트워크 없음."""
import json
from pathlib import Path

import pytest

from app.config import load_common_graph
from app.extract import (
    TAG_ENTITY_TYPE,
    TAG_LINK_MARK,
    TAG_LINK_MAX,
    TAG_LINK_THRESHOLD,
    TAG_PROMPT_VARIANTS,
    concept_names,
    controlled_vocabulary,
    example_bodies,
    filter_example_copies,
    merge_tag_links,
    parse_tag_links,
    select_tag_links,
    subject_matches,
    tag_link_additions,
    tag_link_system_prompt,
    tag_link_targets,
    tag_link_user,
)
from app.extract import (
    DEFAULT_TAG_LINK_TYPES,
    TAG_LINK_TYPE_MODES,
    retype_unknown_abstract,
    rule_mention,
)
from app.extract import filter_extraction
from app.extract import (
    DEFAULT_STEP1_TAGS,
    STEP1_TAG_MODES,
    TAG_VERIFY_MARK,
    TAG_VERIFY_VARIANTS,
    drop_step1_tag_relations,
    parse_tag_verify,
    step1_tag_relations,
    tag_verified,
    tag_verify_system_prompt,
    tag_verify_user,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMON_GRAPH = REPO_ROOT / "extension" / "data" / "common" / "maplestory.json"


@pytest.fixture(scope="module")
def graph() -> dict:
    return load_common_graph(COMMON_GRAPH)


@pytest.fixture(scope="module")
def vocab(graph) -> list[str]:
    return controlled_vocabulary(graph)


# ── 예시 베낌 거름 ────────────────────────────────────


def test_example_bodies_match_prompt_examples():
    assert len(example_bodies("v1")) == 2 and len(example_bodies("v2")) == 4
    assert example_bodies("v1")[1]["entities"][1]["name"] == "결정석"


def test_filter_example_copies_drops_copied_names_and_descriptions():
    text = "몬스터파크는 하루 입장 횟수가 정해진 사냥터다. 메소를 내고 입장한다."
    copied_desc = example_bodies("v1")[0]["entities"][1]["description"]  # 메소 설명(스타포스 강화 이야기)
    ents = [
        {"name": "몬스터파크", "type": "게임시스템", "description": "하루 입장 횟수가 정해진 사냥터다."},
        {"name": "메소", "type": "재화", "description": "입장할 때 내는 화폐다."},  # 예시 이름이지만 원문에 있음
        {"name": "결정석", "type": "아이템", "description": "보스 보상이다."},  # 원문에 없는 예시 이름
        {"name": "입장료", "type": "재화", "description": copied_desc},  # 예시 설명을 글자 그대로 베낌
        {"name": "기간당 한도", "type": "추상구조", "description": "기간마다 상한."},  # 통제 어휘는 이름만으로 안 버림
    ]
    rels = [
        {"source": "몬스터파크", "target": "기간당 한도", "description": "하루 입장 횟수가 정해져 있다."},
        {"source": "결정석", "target": "메소", "description": "판다."},  # 버린 엔티티에 걸림
        {"source": "몬스터파크", "target": "메소", "description": "스타포스 강화는 시도할 때마다 메소를 비용으로 쓴다."},
    ]
    kept, kept_r, dropped = filter_example_copies(text, ents, rels, "v1")
    assert [e["name"] for e in kept] == ["몬스터파크", "메소", "기간당 한도"]
    assert dropped == ["결정석", "입장료"]
    assert kept_r == [rels[0]]  # 예시 관계 설명을 베낀 관계도 버린다
    assert len(ents) == 5 and len(rels) == 3  # 입력은 그대로


def test_filter_example_copies_keeps_example_text_that_is_really_in_the_input():
    body = example_bodies("v1")[0]
    text = "스타포스 강화는 메소를 내고 장비에 별을 붙여 능력치를 올리는 강화 시스템이다."
    kept, rels, dropped = filter_example_copies(text, body["entities"][:1], [], "v1")
    assert dropped == [] and len(kept) == 1  # 설명이 원문에 그대로 있으면 베낌이 아니다


# ── 2단계 프롬프트 ────────────────────────────────────


def test_tag_link_system_prompt_lists_vocabulary_without_examples(graph, vocab):
    system = tag_link_system_prompt(graph)
    assert system.startswith(TAG_LINK_MARK)
    for label in vocab:  # 규칙 9: 통제 어휘 전부, 같은 원본(tag_lines)에서
        assert f"- {label}" in system
    assert '"tags"' in system and "빈 목록" in system  # 없음 선택지
    for name in ("결정석", "주간 보스", "예시"):  # 예시를 넣지 않는다(베낌 방지)
        assert name not in system
    assert len(system) < 5000  # 짧은 프롬프트(1단계 v1은 약 11,600자)


def test_tag_link_user_has_chunk_and_concept():
    u = tag_link_user("청크 글", {"name": "스타포스 강화", "type": "게임시스템", "description": "강화 시스템"})
    assert u.startswith("[입력]\n청크 글\n\n[개념] 스타포스 강화 (게임시스템): 강화 시스템")
    assert "[개념] 메소 (재화)\n" in tag_link_user("x", {"entity_name": "메소", "entity_type": "재화"})


def test_tag_link_targets_only_kept_game_systems_once(vocab):
    ents = [
        {"name": "스타포스 강화", "type": "게임시스템", "description": "a"},
        {"name": "스타포스 강화", "type": "게임 시스템", "description": "b"},  # 같은 이름(유형은 공백 무시)
        {"name": "메소", "type": "재화"},
        {"name": "버닝", "type": "Other"},  # 목록 밖 유형은 후처리가 버림
        {"name": "확률형 강화", "type": "추상구조"},
        {"name": "주간 보스", "type": "보스"},
        {"name": "HEXA 매트릭스", "type": "게임시스템"},
    ]
    targets = tag_link_targets(ents, [], vocab)
    assert [t["name"] for t in targets] == ["스타포스 강화", "HEXA 매트릭스"]
    assert targets[0]["description"] == "a"


# ── 2단계 응답 읽기·고르기 ─────────────────────────────


def test_parse_tag_links_accepts_shapes():
    assert parse_tag_links('{"tags": []}') == []
    one = parse_tag_links('{"tags": [{"label": "확률형 강화", "confidence": 0.8, "evidence": "확률"}]}')
    assert one == [{"label": "확률형 강화", "confidence": 0.8, "evidence": "확률"}]
    fenced = parse_tag_links('결과예요.\n```json\n{"tags": [{"label": "기간당 한도", "confidence": "0.9"}]}\n```')
    assert fenced[0]["label"] == "기간당 한도" and fenced[0]["confidence"] == 0.9
    assert parse_tag_links('["확률형 강화"]') == [{"label": "확률형 강화", "confidence": 0.0, "evidence": ""}]
    assert parse_tag_links('{"labels": [{"label": "x", "confidence": "높음"}]}')[0]["confidence"] == 0.0
    with pytest.raises(ValueError):
        parse_tag_links("모르겠어요")


def test_select_tag_links_filters_outside_low_evidence_dup_over(vocab):
    text = "별이 높아질수록 성공 확률은 낮아지고 비용은 커진다. 실패하면 장비가 파괴될 수 있다."
    items = [
        {"label": "확률형 강화", "confidence": 0.95, "evidence": "성공 확률은 낮아지고"},
        {"label": "확률형강화", "confidence": 0.9, "evidence": "성공 확률은 낮아지고"},  # 중복(공백만 다름)
        {"label": "목록밖구조", "confidence": 0.99, "evidence": "비용은 커진다"},  # 규칙 9
        {"label": "단계별 비용 증가", "confidence": 0.5, "evidence": "비용은 커진다"},  # 문턱 아래
        {"label": "기간당 한도", "confidence": 0.9, "evidence": "일주일에 한 번"},  # 원문에 없는 근거
        {"label": "보유 자산 손실 위험", "confidence": 0.8, "evidence": "장비가  파괴될 수"},  # 공백 무시하면 있음
        {"label": "최소 요구 조건", "confidence": 0.75, "evidence": "별이 높아질수록"},  # 상한(2개) 초과
    ]
    picked, why = select_tag_links(items, text, vocab)
    assert [p["label"] for p in picked] == ["확률형 강화", "보유 자산 손실 위험"]
    assert why == {"outside": 1, "low": 1, "evidence": 1, "subject": 0, "dup": 1, "over": 1}
    assert TAG_LINK_MAX == 2 and TAG_LINK_THRESHOLD == 0.7
    # 근거 확인을 끄면 근거 없는 답도 문턱만 넘으면 쓴다(표에서 비교용)
    picked, _ = select_tag_links([items[4]], text, vocab, require_evidence=False)
    assert [p["label"] for p in picked] == ["기간당 한도"]
    picked, why = select_tag_links([items[3]], text, vocab, threshold=0.4)
    assert len(picked) == 1 and why["low"] == 0


def test_parse_tag_links_reads_fence_first_and_keeps_subject():
    # T-233 patch-806 퀵패스: 펜스 뒤 설명에 대괄호가 있어 예전에는 응답 실패로 셌다
    note = ('```json\n{"tags": [{"label": "단계별 비용 증가", "confidence": 0.0, "evidence": "가격 변경"}]}\n```\n\n'
            '*(참고: [입력] 내용 중 "가격"은 [통제 어휘] 중 가장 가까운 구조를 고른 것이에요.)*')
    assert parse_tag_links(note) == [{"label": "단계별 비용 증가", "confidence": 0.0, "evidence": "가격 변경"}]
    two = parse_tag_links('```\n{"tags": []}\n```\n그리고 ```json\n{"tags": [1]}\n```')
    assert two == []  # 펜스가 여럿이면 처음 읽히는 것
    sub = parse_tag_links('{"tags": [{"label": "기간당 한도", "confidence": 0.9, "evidence": "하루", "subject": " 몬스터파크 "}]}')
    assert sub[0]["subject"] == "몬스터파크"
    assert "subject" not in parse_tag_links('{"tags": [{"label": "기간당 한도"}]}')[0]  # v1 답 모양 그대로


def test_tag_link_system_prompt_v2_asks_subject(graph, vocab):
    assert TAG_PROMPT_VARIANTS == ("v1", "v2", "v3")
    v1, v2 = tag_link_system_prompt(graph, "v1"), tag_link_system_prompt(graph, "v2")
    assert v2 == tag_link_system_prompt(graph) and "subject" not in v1  # 운영 기본은 v2(T-236), v1은 T-233 그대로
    assert v2.startswith(TAG_LINK_MARK) and '"subject"' in v2 and "[개념] 자체의 규칙" in v2
    assert all(f"- {label}" in v2 for label in vocab) and len(v2) < 5000
    for name in ("결정석", "주간 보스", "예시"):
        assert name not in v2
    with pytest.raises(ValueError):
        tag_link_system_prompt(graph, "v4")


def test_concept_names_and_subject_matches(graph):
    names = concept_names("몬파", graph)
    assert names[0] == "몬파" and "몬스터파크" in names  # 별칭으로 물어도 노드 라벨까지
    assert concept_names("그래프에 없는 개념", graph) == ["그래프에 없는 개념"]
    assert subject_matches("몬스터파크", names) and subject_matches("몬스터 파크 입장", names)  # 공백 무시·품음
    assert subject_matches("버닝", ["버닝 필드"])  # 이름 안에 듦
    assert not subject_matches("버닝 필드", ["파티 퀘스트"]) and not subject_matches("", ["파티 퀘스트"])
    assert not subject_matches(None, ["파티 퀘스트"])


def test_select_tag_links_subject_filter_for_v2(vocab):
    text = "버닝 단계가 높을수록 추가 경험치 획득량 증가. 파티 퀘스트는 하루 3번만 할 수 있다."
    items = [
        {"label": "한시적 배율 효과", "confidence": 0.95, "evidence": "버닝 단계가 높을수록", "subject": "버닝 필드"},
        {"label": "기간당 한도", "confidence": 0.9, "evidence": "하루 3번만", "subject": "파티 퀘스트"},
        {"label": "단계적 해금", "confidence": 0.9, "evidence": "파티 퀘스트는"},  # subject 없음
    ]
    picked, why = select_tag_links(items, text, vocab, subject_names=["파티 퀘스트", "파퀘"])
    assert [p["label"] for p in picked] == ["기간당 한도"] and why["subject"] == 2
    picked, why = select_tag_links(items, text, vocab)  # subject_names 없으면(v1) 확인 안 함
    assert len(picked) == 2 and why["subject"] == 0 and why["over"] == 1


def test_tag_link_additions_make_abstract_entities_and_relations(graph):
    ents, rels = tag_link_additions("스타포스 강화", [{"label": "확률형 강화", "confidence": 0.9, "evidence": "확률"}], graph)
    assert ents[0]["name"] == "확률형 강화" and ents[0]["type"] == TAG_ENTITY_TYPE and ents[0]["description"]
    assert rels == [{"source": "스타포스 강화", "target": "확률형 강화", "keywords": "추상구조", "description": "확률"}]
    assert json.dumps(rels, ensure_ascii=False)  # 운영 결과 파일에 그대로 쓸 수 있는 모양


def test_merge_tag_links_skips_existing_entities_and_pairs():
    ents = [{"name": "스타포스 강화", "type": "게임시스템"}, {"name": "확률형 강화", "type": TAG_ENTITY_TYPE}]
    rels = [{"source": "확률형 강화", "target": "스타포스 강화", "description": "1단계"}]  # 방향 반대여도 같은 짝
    add_e = [{"name": "확률형 강화", "type": TAG_ENTITY_TYPE}, {"name": "단계별 비용 증가", "type": TAG_ENTITY_TYPE}]
    add_r = [{"source": "스타포스 강화", "target": "확률형 강화", "description": "근거"},
             {"source": "스타포스 강화", "target": "단계별 비용 증가", "description": "근거"}]
    out_e, out_r, added = merge_tag_links(ents, rels, add_e, add_r)
    assert [e["name"] for e in out_e] == ["스타포스 강화", "확률형 강화", "단계별 비용 증가"]
    assert [r["target"] for r in out_r] == ["스타포스 강화", "단계별 비용 증가"] and added == 1
    assert len(ents) == 2 and len(rels) == 1  # 입력은 그대로


# ── 1단계 태그 관계 확인(T-238) ─────────────────────────


def test_step1_tag_modes():
    assert STEP1_TAG_MODES == ("keep", "verify", "drop", "verify-all") and DEFAULT_STEP1_TAGS in STEP1_TAG_MODES


def test_tag_verify_prompt_and_user(graph, vocab):
    system = tag_verify_system_prompt(graph)
    assert system.startswith(TAG_VERIFY_MARK) and not system.startswith(TAG_LINK_MARK)
    assert '"subject"' in system and '"ok"' in system and "[개념] 자체의 규칙" in system
    assert "진행 기간" in system  # 행사 기간을 시간대·기간 한도로 보지 않게(T-236 틀린 연결)
    assert all(f"- {label}" in system for label in vocab) and len(system) < 5000
    for name in ("결정석", "주간 보스", "예시"):
        assert name not in system
    user = tag_verify_user("몬스터파크는 하루 7회.", "몬스터파크", "기간당 한도", graph)
    assert user.startswith("[입력]\n몬스터파크는 하루 7회.") and "[개념] 몬스터파크" in user
    assert "[구조] 기간당 한도: 일정 기간 안에" in user
    assert tag_verify_user("글", "x", "목록 밖", graph).endswith("[구조] 목록 밖")


def test_step1_tag_relations_pairs_once_and_skips_non_tag(vocab):
    ents = [{"name": "몬스터파크", "type": "게임시스템"}, {"name": "메소", "type": "재화"},
            {"name": "기간당 한도", "type": TAG_ENTITY_TYPE}]
    rels = [
        {"source": "몬스터파크", "target": "기간당 한도"},
        {"source": "기간당한도", "target": "몬스터 파크"},  # 방향·공백만 다른 같은 짝
        {"source": "몬스터파크", "target": "메소"},  # 태그 관계 아님
        {"source": "기간당 한도", "target": "최소 요구 조건"},  # 둘 다 라벨
        {"source": "메소", "target": "목록밖구조"},  # 목록 밖은 filter_extraction이 버림
        {"source": "메소", "target": "희소성 가치"},
    ]
    assert step1_tag_relations(ents, rels, vocab) == [("몬스터파크", "기간당 한도"), ("메소", "희소성 가치")]


def test_parse_tag_verify_shapes():
    assert parse_tag_verify('```json\n{"ok": true, "confidence": 0.9, "evidence": " 하루 7회 ", "subject": "몬파"}\n```') == {
        "ok": True, "confidence": 0.9, "evidence": "하루 7회", "subject": "몬파"}
    a = parse_tag_verify('답: {"ok": "false", "confidence": "높음"} 끝')
    assert a == {"ok": False, "confidence": 0.0, "evidence": "", "subject": ""}
    assert parse_tag_verify('{"ok": "True"}')["ok"] is True and parse_tag_verify('{"ok": 1}')["ok"] is False
    for bad in ("모르겠어요", "[1, 2]", ""):
        with pytest.raises(ValueError):
            parse_tag_verify(bad)


def test_tag_verified_reasons():
    text = "몬스터파크는 하루 7회까지 클리어 가능. 버닝 단계가 높을수록 경험치 증가."
    names = ["몬스터파크", "몬파"]
    good = {"ok": True, "confidence": 0.95, "evidence": "하루 7회까지", "subject": "몬스터 파크"}
    assert tag_verified(good, text, names) is None
    assert tag_verified({**good, "ok": False}, text, names) == "not_ok"
    assert tag_verified({**good, "confidence": 0.5}, text, names) == "low"
    assert tag_verified({**good, "confidence": 0.5}, text, names, threshold=0.4) is None
    assert tag_verified({**good, "evidence": "하루 14회"}, text, names) == "evidence"
    assert tag_verified({**good, "evidence": ""}, text, names) == "evidence"
    assert tag_verified({**good, "evidence": "버닝 단계가", "subject": "버닝 필드"}, text, names) == "subject"


def test_drop_step1_tag_relations_keeps_listed_and_other_relations(vocab):
    rels = [
        {"source": "몬스터파크", "target": "기간당 한도"},
        {"source": "최소 요구 조건", "target": "몬스터파크"},
        {"source": "몬스터파크", "target": "메소"},
    ]
    out = drop_step1_tag_relations(rels, vocab, [("몬스터파크", "최소 요구 조건")])
    assert out == rels[1:]
    assert drop_step1_tag_relations(rels, vocab) == rels[2:]  # keep 없으면 태그 관계 모두 버림
    assert len(rels) == 3


def test_tag_verify_prompt_v2_adds_gate_and_part_subject_rules(graph):
    assert TAG_VERIFY_VARIANTS == ("v1", "v2", "v3")
    v1, v2 = tag_verify_system_prompt(graph, "v1"), tag_verify_system_prompt(graph, "v2")
    assert v2.startswith(TAG_VERIFY_MARK)
    assert "단계적 해금에 맞는다" in v2 and "단계적 해금에 맞는다" not in v1
    assert "[개념]의 일부" in v2 and "[개념]의 일부" not in v1 and "진행 기간" in v2
    with pytest.raises(ValueError):
        tag_verify_system_prompt(graph, "v4")


def test_tag_verify_prompt_v3_keeps_v2_rules_and_asks_evidence_first(graph):
    """v3(T-240): v2 규칙 그대로 + 근거 구절·대상을 먼저 쓰고 ok는 마지막(JSON 키 순서도)."""
    v2, v3 = tag_verify_system_prompt(graph, "v2"), tag_verify_system_prompt(graph, "v3")
    rules = [line for line in v2.split("[통제 어휘]")[0].splitlines() if line and not line.startswith("JSON")]
    assert all(line in v3 for line in rules)
    assert "가장 잘 뒷받침하는 구절을 찾아" in v3 and "가장 잘 뒷받침하는" not in v2
    assert "[개념]에 딸린 값" in v3 and "[개념]에 딸린 값" not in v2
    assert '{"evidence": "...", "subject": "...", "ok": true, "confidence": 0.0}' in v3
    assert '{"ok": true, "confidence": 0.0, "evidence": "...", "subject": "..."}' in v2
    # 읽는 쪽은 키 순서와 상관없다
    assert parse_tag_verify('{"evidence": "a", "subject": "b", "ok": true, "confidence": 0.9}') == {
        "ok": True, "confidence": 0.9, "evidence": "a", "subject": "b"}


def test_subject_matches_strict_rejects_shorter_subject_unless_generic_suffix():
    """strict(T-240): subject가 개념 이름을 품으면 맞음. subject가 이름의 앞부분이면 꼬리가 강화·시스템·콘텐츠일 때만."""
    assert subject_matches("V 매트릭스 포인트", ["V 매트릭스"], "strict")  # 하위 항목
    assert subject_matches("몬스터파크", ["몬스터파크", "몬파"], "strict")
    assert subject_matches("스타포스", ["스타포스 강화"], "strict")  # 일반 꼬리말
    assert not subject_matches("무릉도장", ["무릉도장 포인트샵"], "strict")  # 따로 있는 시설
    assert not subject_matches("메소마켓", ["메소"], "strict") and subject_matches("메소마켓", ["메소"])  # 낱말이 아님
    assert subject_matches("하위 아케인리버 지역의 일일 퀘스트", ["일일 퀘스트"], "strict")  # 낱말로 듦
    assert subject_matches("V매트릭스", ["V 매트릭스"], "strict")  # 공백 무시로 같음
    assert subject_matches("챌린저스 패스 레벨, 주간미션 진행도", ["주간 미션"], "strict")
    assert subject_matches("무릉도장", ["무릉도장 포인트샵"])  # contain(기본)은 통과(T-238까지)
    assert not subject_matches("버닝", ["버닝 필드"], "strict") and not subject_matches("", ["x"], "strict")
    with pytest.raises(ValueError):
        subject_matches("a", ["a"], "loose")


def test_select_tag_links_and_tag_verified_take_subject_mode(vocab):
    text = "무릉도장 포인트는 일주일에 최대 3000점까지 얻는다."
    items = [{"label": "기간당 한도", "confidence": 0.9, "evidence": "일주일에 최대 3000점까지", "subject": "무릉도장"}]
    names = ["무릉도장 포인트샵"]
    assert len(select_tag_links(items, text, vocab, subject_names=names)[0]) == 1
    picked, why = select_tag_links(items, text, vocab, subject_names=names, subject_mode="strict")
    assert picked == [] and why["subject"] == 1
    ans = {"ok": True, "confidence": 0.9, "evidence": "일주일에 최대 3000점까지", "subject": "무릉도장"}
    assert tag_verified(ans, text, names) is None and tag_verified(ans, text, names, subject_mode="strict") == "subject"


def test_rule_mention_needs_rule_word_on_line_or_next_line():
    text = "익스트림 골드\n30분간 경험치 획득량 10% 증가\n\n오염된 곰의 체력이 감소됩니다.\n메소\n코어 젬스톤 50개"
    assert rule_mention(text, "익스트림 골드")  # 표: 이름 칸 다음 줄이 설명
    assert not rule_mention(text, "오염된 곰")  # 수치 조정 줄(증가·감소)은 규칙 표지가 아님
    assert not rule_mention(text, "메소") and not rule_mention(text, "없는 이름") and not rule_mention(text, "")


def test_tag_link_targets_wide_adds_rule_like_items_and_regions_after_systems(vocab):
    """wide(T-240): 게임시스템 뒤에 규칙처럼 쓰인 아이템·지역·재화(보스는 아님)를 묻는다. system은 지금 그대로."""
    text = ("무릉도장은 하루 1회 입장 가능. 파티 퀘스트\n레벨 50 이상만 입장\n메소 획득\n"
            "스타포스 강화\n주간 보스는 일주일에 최대 12회")
    ents = [
        {"name": "무릉도장", "type": "지역"},
        {"name": "스타포스 강화", "type": "게임시스템"},
        {"name": "파티 퀘스트", "type": "아이템"},
        {"name": "메소", "type": "재화"},  # 규칙 표지 없음
        {"name": "주간 보스", "type": "보스"},  # 넓힌 유형 밖
    ]
    assert [t["name"] for t in tag_link_targets(ents, [], vocab)] == ["스타포스 강화"]
    assert [t["name"] for t in tag_link_targets(ents, [], vocab, "system", text)] == ["스타포스 강화"]
    wide = tag_link_targets(ents, [], vocab, "wide", text)
    assert [t["name"] for t in wide] == ["스타포스 강화", "무릉도장", "파티 퀘스트"] and wide[1]["type"] == "지역"
    assert TAG_LINK_TYPE_MODES == ("system", "wide") and DEFAULT_TAG_LINK_TYPES in TAG_LINK_TYPE_MODES
    with pytest.raises(ValueError):
        tag_link_targets(ents, [], vocab, "all", text)


def test_tag_link_system_prompt_v3_adds_item_table_rules_only(graph):
    # T-245: v3 = v2 + 표 효과 칸·아이템 효과도 그 개념의 규칙이라는 두 줄. 기본은 v2 그대로
    v2, v3 = tag_link_system_prompt(graph, "v2"), tag_link_system_prompt(graph, "v3")
    assert v3.startswith(TAG_LINK_MARK) and '"subject"' in v3 and "[개념] 자체의 규칙" in v3
    assert "효과 칸" in v3 and "효과 칸" not in v2 and "정해진 시간 동안" in v3
    assert [x for x in v3.splitlines() if x not in v2.splitlines()] and set(v2.splitlines()) <= set(v3.splitlines())
    assert tag_link_system_prompt(graph) == v2


def test_retype_unknown_abstract_only_in_text_non_vocab(vocab):
    # T-245 guide-387: 1단계가 "파티"를 추상구조로 내면 목록 밖이라 버려져 2단계가 묻지 못했다
    text = "레벨 10이상이 되면 파티 생성 혹은 파티장 양도로 파티장이 되어 파티를 이끌 수 있습니다."
    label = vocab[0]
    ents = [{"name": "파티", "type": "추상구조"}, {"name": label, "type": "추상구조"},
            {"name": "지어낸 구조", "type": "추상구조"}, {"name": "레벨", "type": "게임시스템"},
            {"entity_name": "파티장", "entity_type": "추상구조"}]
    out = retype_unknown_abstract(ents, vocab, text)
    assert [e.get("type", e.get("entity_type")) for e in out] == ["게임시스템", "추상구조", "추상구조", "게임시스템", "게임시스템"]
    assert ents[0]["type"] == "추상구조"  # 입력은 그대로
    kept, _ = filter_extraction(out, [], vocab)
    assert "파티" in [e.get("name") for e in kept] and "지어낸 구조" not in [e.get("name") for e in kept]
    assert [t["name"] for t in tag_link_targets(out, [], vocab)] == ["파티", "레벨", "파티장"]


# --- T-246: 개념이 나온 줄 단서, 놓친 게임시스템 다시 묻기 ---
from app.extract import (  # noqa: E402
    GLEAN_MARK,
    GLEAN_MAX,
    glean_entities,
    glean_system_prompt,
    glean_user,
    name_lines,
    parse_glean,
)

_BOSS_TEXT = "\n".join([
    "1. 보스 진행하기",
    "- 캐릭터당 일주일에 최대 12개의 주간 보스를 처치할 수 있음",
    "2. 월드 통합 보스 파티",
    "■ 보스 파티 모집 및 가입 신청을 통해 다른 월드의 용사님과 함께 도전 가능",
    "- 200레벨 이상 캐릭터만 파티 모집 및 가입 신청 가능",
    "",
    "3. 연습모드",
])


def test_name_lines_picks_name_line_and_next():
    assert name_lines(_BOSS_TEXT, "보스 파티 모집") == [
        "■ 보스 파티 모집 및 가입 신청을 통해 다른 월드의 용사님과 함께 도전 가능",
        "- 200레벨 이상 캐릭터만 파티 모집 및 가입 신청 가능",
    ]
    assert name_lines(_BOSS_TEXT, "보스파티모집") == name_lines(_BOSS_TEXT, "보스 파티 모집")  # 공백 무시
    assert name_lines(_BOSS_TEXT, "없는 이름") == [] and name_lines(_BOSS_TEXT, "") == []
    assert len(name_lines(_BOSS_TEXT, "보스", limit=3)) == 3


def test_tag_link_user_name_lines_only_when_on():
    ent = {"name": "보스 파티 모집", "type": "게임시스템"}
    off = tag_link_user(_BOSS_TEXT, ent)
    assert "[개념이 나온 줄]" not in off and off == tag_link_user(_BOSS_TEXT, ent, False)
    on = tag_link_user(_BOSS_TEXT, ent, True)
    assert on.startswith(off) and "[개념이 나온 줄]" in on and on.endswith("- 200레벨 이상 캐릭터만 파티 모집 및 가입 신청 가능")
    assert "[개념이 나온 줄]" not in tag_link_user(_BOSS_TEXT, {"name": "없는 이름", "type": "게임시스템"}, True)


def test_glean_prompt_and_user():
    p = glean_system_prompt()
    assert p.startswith(GLEAN_MARK) and '"systems"' in p and str(GLEAN_MAX) in p
    u = glean_user("글", ["퀵패스", "", "에디셔널 큐브"])
    assert u.endswith("[이미 뽑은 개념]\n퀵패스, 에디셔널 큐브") and glean_user("글", []).endswith("(없음)")


def test_parse_glean():
    c = '```json\n{"systems": [{"name": "데일리 기프트", "evidence": "21일차"}, "x", {"name": 1}]}\n```'
    assert parse_glean(c) == [{"name": "데일리 기프트", "evidence": "21일차"}, {"name": "1", "evidence": ""}]
    with pytest.raises(ValueError):
        parse_glean("없음")
    with pytest.raises(ValueError):
        parse_glean('{"tags": []}')


def test_glean_entities_keeps_only_grounded_new_names(vocab):
    text = "데일리 기프트 개편\n■ 데일리 기프트의 완료 보상이 변경됩니다.\n- 21일차: 메이플 실버 주화 5개\n퀵패스 추가"
    items = [{"name": "데일리 기프트", "evidence": "21일차: 메이플 실버 주화 5개"},
             {"name": "데일리 기프트", "evidence": "21일차"},          # 같은 이름은 한 번
             {"name": "퀵패스", "evidence": "퀵패스 추가"},              # 이미 뽑음
             {"name": "출석 체크", "evidence": "21일차"},               # 이름이 글에 없음(지어냄)
             {"name": "데일리기프트 개편", "evidence": "지어낸 근거"},    # 근거가 글에 없음
             {"name": vocab[0], "evidence": "21일차"},                  # 통제 어휘 라벨
             {"name": "메이플 실버 주화", "evidence": ""}]               # 근거 없음
    out = glean_entities(items, text, [{"name": "퀵패스", "type": "게임시스템"}], vocab)
    assert out == [{"name": "데일리 기프트", "type": "게임시스템", "description": "21일차: 메이플 실버 주화 5개"}]
    many = [{"name": n, "evidence": "21일차"} for n in ("데일리 기프트", "완료 보상", "메이플 실버 주화", "개편")]
    assert len(glean_entities(many, text, [], vocab)) == GLEAN_MAX
