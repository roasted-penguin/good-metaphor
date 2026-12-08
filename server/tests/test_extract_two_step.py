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
    assert TAG_PROMPT_VARIANTS == ("v1", "v2")
    v1, v2 = tag_link_system_prompt(graph, "v1"), tag_link_system_prompt(graph, "v2")
    assert v2 == tag_link_system_prompt(graph) and "subject" not in v1  # 운영 기본은 v2(T-236), v1은 T-233 그대로
    assert v2.startswith(TAG_LINK_MARK) and '"subject"' in v2 and "[개념] 자체의 규칙" in v2
    assert all(f"- {label}" in v2 for label in vocab) and len(v2) < 5000
    for name in ("결정석", "주간 보스", "예시"):
        assert name not in v2
    with pytest.raises(ValueError):
        tag_link_system_prompt(graph, "v3")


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
