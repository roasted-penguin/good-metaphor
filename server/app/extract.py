"""맥 Ollama 추출 노드용 LightRAG 추출 설정(T-412)과 목록 밖 추상구조 후처리.

lightrag-hku 1.5.7 기준(설치된 소스로 확인).
- 엔티티 유형: 1.5.7에는 `addon_params["entity_types"]`가 없다(ENTITY_TYPES 환경변수는 오히려 SystemExit).
  유형 안내는 `addon_params["entity_types_guidance"]` 문자열 하나로 넘기고, 추출 system·user 프롬프트의
  `---Entity Types---` 자리에 그대로 들어간다. 그래서 통제 어휘·용어 사전·"목록 밖 추상구조 금지" 지시도 여기에 싣는다.
- 출력 언어: `addon_params["language"]`(기본 "English").
- JSON 모드: `LightRAG(entity_extraction_use_json=True)`(환경변수 `ENTITY_EXTRACTION_USE_JSON=true`와 같다).
  이때 프롬프트는 `PROMPTS["entity_extraction_json_system_prompt"]`와 `PROMPTS["entity_extraction_json_examples"]`를 쓴다.
- 예시: addon_params로는 못 넘긴다(ENTITY_TYPE_PROMPT_FILE YAML 또는 전역 PROMPTS뿐). 전역을 잠깐 바꾸는
  `extraction_prompts()` 컨텍스트 매니저로 감싸고, 나갈 때 되돌린다.

규칙 9: 통제 어휘는 공통 그래프 tags에서만 만든다(app.prompts.vocabulary_tags, 질의 키워드 프롬프트와 같은 함수).
규칙 2·11: 예시는 공통 그래프 facts 범위 안 사실만 쓰고, 수치·확률·멸칭·실존 인물을 넣지 않는다.
"""
from __future__ import annotations

import json
import re
from contextlib import contextmanager
from typing import Any, Iterable, Iterator, Mapping

from app.prompts import tag_lines, vocabulary_tags
from app.seed import TAG_ENTITY_TYPE, label_with_aliases

ENTITY_TYPES: list[str] = ["게임시스템", "재화", "아이템", "보스", "지역", "추상구조"]
# 마지막 "추상구조"는 시드 주입의 태그 엔티티 유형(app.seed.TAG_ENTITY_TYPE)과 같아야 한다(테스트가 확인).

EXTRACTION_LANGUAGE = "Korean"

# 추출 프롬프트 판본(T-209). v1 = T-412 그대로(운영 기본), v2 = "태그는 관계로" 규칙 + 예시 4개.
# v2는 맥 밤 시간창 A/B(tools.ab_extract --prompt v2)로 잰 뒤에만 기본값으로 올린다.
# v3(T-242) = v1 + 게임시스템 기준: 입력이 규칙을 말하는 것만 게임시스템으로 뽑는다(하네스 스위치, 운영 기본 아님).
PROMPT_VARIANTS = ("v1", "v2", "v3")
DEFAULT_PROMPT = "v1"

_ENTITY_TYPE_DESC = {
    "게임시스템": "강화·성장·전투 같은 게임 규칙이나 콘텐츠",
    "재화": "게임 안에서 돈처럼 주고받는 것",
    "아이템": "얻거나 사고팔거나 쓰는 물건·소모품·장비",
    "보스": "잡아서 보상을 얻는 강한 몬스터",
    "지역": "맵·지역 이름",
    "추상구조": "게임 밖에서도 통하는 일반 구조. 아래 [통제 어휘] 라벨만 쓴다",
}


def controlled_vocabulary(graph: Mapping[str, Any]) -> list[str]:
    """통제 어휘 = 공통 그래프 tags의 라벨(파일 순서). 질의 키워드 프롬프트와 같은 목록."""
    return [t["label"] for t in vocabulary_tags(graph.get("tags", []))]


def glossary(graph: Mapping[str, Any]) -> list[str]:
    """메이플 용어 사전: 노드마다 "라벨(별칭들): facts 첫 문장" 한 줄. 별칭(게임 은어)이 없으면 "라벨: facts 첫 문장"(T-114)."""
    return [f"{label_with_aliases(n)}: {n['facts'][0]}" for n in graph.get("nodes", []) if n.get("label") and n.get("facts")]


# v2 관계 규칙(T-209). T-413 실측: 추상구조를 엔티티로만 선언하고 관계로 잇지 않거나, 보상표·지역 목록을
# 하나하나 엔티티로 뽑거나, 근거 없이 '최소 요구 조건'·'단계적 해금'·'기간당 한도'를 붙이는 일이 잦았다.
_LINK_RULES_V2 = [
    "",
    "[관계 규칙] 추상구조는 엔티티로 선언만 하지 않는다. 그 구조를 가진 게임 개념에서 추상구조로 가는 관계로 꼭 잇는다.",
    "- 게임시스템·보스 엔티티는 입력이 그 구조를 말하면 맞는 통제 어휘 1~2개와 관계로 잇는다.",
    "- 아이템·재화·지역은 그것을 쓰거나 주는 게임시스템·보스와 잇는다. 입력이 그 아이템의 구조를 직접 말할 때만 추상구조와 잇는다.",
    "- 입력에 근거가 없으면 추상구조를 붙이지 않는다. 조건·해금·횟수 제한을 입력이 말할 때만 그 라벨을 쓴다.",
    "- 보상표·목록처럼 이름만 나열된 아이템·지역·역할은 하나하나 엔티티로 뽑지 않는다.",
]


# v3 게임시스템 기준(T-242). T-240까지 고정본 게임시스템 52개 중 맞는 연결이 판정된 것은 23개뿐이었고, 나머지는
# 목차·행사 목록·보상표에 이름만 나오거나 UI 항목이었다. 규칙을 말하는 것만 게임시스템으로 세게 하고, 규칙을 말하는
# 아이템(효과 시간·확률·횟수)은 게임시스템으로 올려 2단계 태그 연결이 묻게 한다.
_SYSTEM_DESC_V3 = "입력이 그 규칙·작동 방식을 직접 말하는 강화·성장·전투 같은 게임 규칙이나 콘텐츠"
_SYSTEM_RULES_V3 = [
    "",
    "[게임시스템 기준] 게임시스템은 입력이 그 규칙·작동 방식(참여 조건, 횟수·기간 한도, 확률, 비용, 해금, 시간, 공유 등)을 "
    "직접 말하는 것만 뽑는다.",
    "- 이름만 나오거나 목차·보상표·행사 목록·바로가기 안내에만 나오는 것은 게임시스템으로 뽑지 않는다.",
    "- UI 버튼·단축키·설정 항목 이름은 게임시스템으로 뽑지 않는다.",
    "- 아이템·소모품이라도 입력이 그 쓰임의 규칙(효과 시간, 성공 확률, 남은 횟수 등)을 말하면 게임시스템으로 뽑는다.",
]


def _entity_types_guidance(graph: Mapping[str, Any], prompt: str = DEFAULT_PROMPT) -> str:
    desc = {**_ENTITY_TYPE_DESC, **({"게임시스템": _SYSTEM_DESC_V3} if prompt == "v3" else {})}
    return "\n".join([
        "각 엔티티의 type은 아래 6개 중 하나만 쓴다. 맞는 것이 없으면 그 엔티티는 뽑지 않는다.",
        *[f"- {t}: {desc[t]}" for t in ENTITY_TYPES],
        *(_SYSTEM_RULES_V3 if prompt == "v3" else []),
        "",
        "[통제 어휘] 추상구조 엔티티의 name은 아래 라벨 중 하나를 글자 그대로 쓴다.",
        "목록 밖 추상구조는 만들지 않는다. 맞는 라벨이 없으면 추상구조 엔티티와 그 관계를 빼고 출력한다.",
        *tag_lines(graph.get("tags", [])),
        *(_LINK_RULES_V2 if prompt == "v2" else []),
        "",
        "[메이플 용어 사전] 입력에 이 용어가 나오면 같은 이름으로 쓴다. 사전 내용은 입력에 없는 사실을 지어내는 데 쓰지 않는다.",
        *[f"- {line}" for line in glossary(graph)],
    ])


def _example(n: int, text: str, entities: list[dict[str, str]], relationships: list[dict[str, str]]) -> str:
    body = json.dumps({"entities": entities, "relationships": relationships}, ensure_ascii=False, indent=2)
    return f"예시 {n} 입력: {text}\n예시 {n} 출력:\n{body}"


def _examples(prompt: str = DEFAULT_PROMPT) -> list[str]:
    """메이플 가이드 문장 → 엔티티·관계 JSON 예시(v1·v3 2개, v2 4개). 사실은 공통 그래프 facts 안에서만(규칙 2)."""
    return _examples_v2() if prompt == "v2" else _examples_v1()


def _examples_v1() -> list[str]:
    return [
        _example(
            1,
            "스타포스 강화는 메소를 내고 장비에 별을 붙여 능력치를 올리는 강화 시스템이다. "
            "별이 높아질수록 성공 확률은 낮아지고 한 번 시도하는 메소 비용은 커진다.",
            [
                {"name": "스타포스 강화", "type": "게임시스템", "description": "메소를 내고 장비에 별을 붙여 능력치를 올리는 강화 시스템이다."},
                {"name": "메소", "type": "재화", "description": "스타포스 강화를 시도할 때 내는 게임 내 화폐이다."},
                {"name": "확률형 강화", "type": "추상구조", "description": "단계가 높아질수록 성공 확률이 낮아지는 강화 구조이다."},
                {"name": "단계별 비용 증가", "type": "추상구조", "description": "단계가 오를수록 한 번 시도하는 비용이 커지는 구조이다."},
            ],
            [
                {"source": "스타포스 강화", "target": "메소", "keywords": "비용", "description": "스타포스 강화는 시도할 때마다 메소를 비용으로 쓴다."},
                {"source": "스타포스 강화", "target": "확률형 강화", "keywords": "확률, 강화", "description": "별이 높아질수록 성공 확률이 낮아진다."},
                {"source": "스타포스 강화", "target": "단계별 비용 증가", "keywords": "비용 증가", "description": "별이 높아질수록 한 번 시도하는 메소 비용이 커진다."},
            ],
        ),
        _example(
            2,
            "강한 보스 중 상당수는 일주일에 한 번만 보상을 받을 수 있다. "
            "보스를 잡으면 나오는 결정석을 상점에 팔아 메소를 번다.",
            [
                {"name": "주간 보스", "type": "보스", "description": "일주일에 한 번만 보상을 받을 수 있는 강한 보스이다."},
                {"name": "결정석", "type": "아이템", "description": "보스를 잡으면 나오고 상점에 팔아 메소로 바꾸는 아이템이다."},
                {"name": "메소", "type": "재화", "description": "결정석을 팔아 버는 게임 내 화폐이다."},
                {"name": "기간당 한도", "type": "추상구조", "description": "정해진 기간마다 얻을 수 있는 양에 상한이 있는 구조이다."},
            ],
            [
                {"source": "주간 보스", "target": "결정석", "keywords": "보상", "description": "주간 보스를 잡으면 결정석이 나온다."},
                {"source": "결정석", "target": "메소", "keywords": "판매", "description": "결정석을 상점에 팔아 메소를 번다."},
                {"source": "주간 보스", "target": "기간당 한도", "keywords": "주간 제한", "description": "주간 보스 보상은 일주일에 한 번만 받을 수 있다."},
            ],
        ),
    ]


def _examples_v2() -> list[str]:
    """v2 예시 4개(T-209). 게임시스템·보스는 입력이 말하는 구조와 잇고, 재화·아이템은 시스템과 잇는다(v1은 2/5만 태그 연결).
    3은 나열된 역할을 뽑지 않는 예, 4는 입력에 구조가 없어 추상구조를 붙이지 않는 예(태그 남발 방지)."""
    return [
        _example(
            1,
            "스타포스 강화는 메소를 내고 장비에 별을 붙여 능력치를 올리는 강화 시스템이다. "
            "별이 높아질수록 성공 확률은 낮아지고 한 번 시도하는 메소 비용은 커진다. "
            "높은 단계에서는 실패하면 장비가 파괴될 수 있다.",
            [
                {"name": "스타포스 강화", "type": "게임시스템", "description": "메소를 내고 장비에 별을 붙여 능력치를 올리는 강화 시스템이다."},
                {"name": "메소", "type": "재화", "description": "스타포스 강화를 시도할 때 내는 게임 내 화폐이다."},
                {"name": "확률형 강화", "type": "추상구조", "description": "단계가 높아질수록 성공 확률이 낮아지는 강화 구조이다."},
                {"name": "단계별 비용 증가", "type": "추상구조", "description": "단계가 오를수록 한 번 시도하는 비용이 커지는 구조이다."},
                {"name": "보유 자산 손실 위험", "type": "추상구조", "description": "강화하다 실패하면 가진 장비를 잃을 수 있는 위험이다."},
            ],
            [
                {"source": "스타포스 강화", "target": "메소", "keywords": "비용", "description": "스타포스 강화는 시도할 때마다 메소를 비용으로 쓴다."},
                {"source": "스타포스 강화", "target": "확률형 강화", "keywords": "확률, 강화", "description": "별이 높아질수록 성공 확률이 낮아진다."},
                {"source": "스타포스 강화", "target": "단계별 비용 증가", "keywords": "비용 증가", "description": "별이 높아질수록 한 번 시도하는 메소 비용이 커진다."},
                {"source": "스타포스 강화", "target": "보유 자산 손실 위험", "keywords": "파괴", "description": "높은 단계에서 실패하면 장비가 파괴될 수 있다."},
            ],
        ),
        _example(
            2,
            "주간 보스는 일주일에 한 번만 보상을 받을 수 있는 강한 보스다. "
            "주간 보스를 잡으면 나오는 결정석을 NPC에게 팔아 메소를 번다.",
            [
                {"name": "주간 보스", "type": "보스", "description": "일주일에 한 번만 보상을 받을 수 있는 강한 보스이다."},
                {"name": "결정석", "type": "아이템", "description": "보스를 잡으면 나오고 NPC에게 팔아 메소로 바꾸는 아이템이다."},
                {"name": "메소", "type": "재화", "description": "결정석을 팔아 버는 게임 내 화폐이다."},
                {"name": "기간당 한도", "type": "추상구조", "description": "정해진 기간마다 얻을 수 있는 양에 상한이 있는 구조이다."},
            ],
            [
                {"source": "주간 보스", "target": "기간당 한도", "keywords": "주간 제한", "description": "주간 보스 보상은 일주일에 한 번만 받을 수 있다."},
                {"source": "주간 보스", "target": "결정석", "keywords": "보상", "description": "주간 보스를 잡으면 결정석이 나온다."},
                {"source": "결정석", "target": "메소", "keywords": "판매", "description": "결정석을 NPC에게 팔아 메소를 번다."},
            ],
        ),
        _example(
            3,
            "여러 명이 파티를 맺어 함께 보스를 잡는다. 파티원마다 딜, 버프, 보조처럼 맡는 역할이 다르다.",
            [
                {"name": "파티", "type": "게임시스템", "description": "여러 명이 함께 보스를 잡으려고 맺는 무리이다."},
                {"name": "보스", "type": "보스", "description": "파티가 함께 잡는 강한 몬스터이다."},
                {"name": "역할 분담", "type": "추상구조", "description": "참여자마다 다른 역할을 맡아 함께 목표를 이루는 구조이다."},
            ],
            [
                {"source": "파티", "target": "역할 분담", "keywords": "역할", "description": "파티원마다 딜, 버프, 보조처럼 맡는 역할이 다르다."},
                {"source": "파티", "target": "보스", "keywords": "공략", "description": "파티를 맺어 함께 보스를 잡는다."},
            ],
        ),
        _example(
            4,
            "HEXA 매트릭스의 스킬을 강화하려면 솔 에르다와 솔 에르다 조각이 필요하다.",
            [
                {"name": "HEXA 매트릭스", "type": "게임시스템", "description": "스킬을 강화하는 성장 시스템이다."},
                {"name": "솔 에르다", "type": "아이템", "description": "HEXA 매트릭스 스킬 강화에 필요한 재료이다."},
                {"name": "솔 에르다 조각", "type": "아이템", "description": "HEXA 매트릭스 스킬 강화에 필요한 재료이다."},
            ],
            [
                {"source": "HEXA 매트릭스", "target": "솔 에르다", "keywords": "재료", "description": "HEXA 매트릭스 스킬을 강화하려면 솔 에르다가 필요하다."},
                {"source": "HEXA 매트릭스", "target": "솔 에르다 조각", "keywords": "재료", "description": "HEXA 매트릭스 스킬을 강화하려면 솔 에르다 조각이 필요하다."},
            ],
        ),
    ]


def build_extraction_config(graph: Mapping[str, Any], prompt: str = DEFAULT_PROMPT) -> dict[str, Any]:
    """LightRAG 1.5.7 추출 설정 조각.

    반환값:
    - addon_params: {"language", "entity_types_guidance"} — LightRAG(addon_params=...)에 그대로 넘긴다.
    - entity_extraction_use_json: True — LightRAG(entity_extraction_use_json=...)에 넘긴다.
    - prompt_overrides: 전역 PROMPTS에 잠깐 덮어쓸 값(예시). extraction_prompts()로 적용한다.
    - prompt: 프롬프트 판본(PROMPT_VARIANTS, 기본 v1 — T-209).
    - entity_types, vocabulary, glossary: 참고·후처리용(filter_extraction에 vocabulary를 넘긴다).

    사용법(맥 추출 노드):
        cfg = build_extraction_config(graph)
        with extraction_prompts(cfg):
            rag = LightRAG(..., entity_extraction_use_json=cfg["entity_extraction_use_json"],
                           addon_params=cfg["addon_params"])
            await rag.initialize_storages()
            await rag.ainsert(text)
    LightRAG는 생성 시(그리고 addon_params가 바뀔 때) 예시를 PROMPTS에서 읽어 캐시하므로, 생성과 삽입을
    모두 컨텍스트 안에서 한다. 추출 결과의 목록 밖 추상구조는 filter_extraction(..., cfg["vocabulary"])로 버린다.
    """
    if prompt not in PROMPT_VARIANTS:
        raise ValueError(f"추출 프롬프트 판본은 {', '.join(PROMPT_VARIANTS)} 중 하나예요: {prompt!r}")
    return {
        "addon_params": {
            "language": EXTRACTION_LANGUAGE,
            "entity_types_guidance": _entity_types_guidance(graph, prompt),
        },
        "entity_extraction_use_json": True,
        "prompt": prompt,
        "prompt_overrides": {"entity_extraction_json_examples": _examples(prompt)},
        "entity_types": list(ENTITY_TYPES),
        "vocabulary": controlled_vocabulary(graph),
        "glossary": glossary(graph),
    }


@contextmanager
def extraction_prompts(config: Mapping[str, Any]) -> Iterator[None]:
    """config["prompt_overrides"]를 전역 lightrag.prompt.PROMPTS에 잠깐 덮어쓰고, 나갈 때(예외여도) 되돌린다."""
    from lightrag.prompt import PROMPTS

    overrides = config.get("prompt_overrides") or {}
    missing = object()
    saved = {k: PROMPTS.get(k, missing) for k in overrides}
    try:
        for k, v in overrides.items():
            PROMPTS[k] = list(v) if isinstance(v, list) else v
        yield
    finally:
        for k, v in saved.items():
            if v is missing:
                PROMPTS.pop(k, None)
            else:
                PROMPTS[k] = v


# --- 후처리: 목록 밖 추상구조 제거(규칙 9) ---

def _get(obj: Mapping[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in obj:
            return obj[k]
    return None


def _norm_name(name: Any) -> str:
    """LightRAG가 엔티티 이름에 쓰는 정규화(normalize_entity_name)와 같게 맞춘다."""
    from lightrag.utils import normalize_entity_name

    return normalize_entity_name(str(name or "")).strip()


def _norm_type(etype: Any) -> str:
    """LightRAG처럼 공백을 지우고 소문자로."""
    return str(etype or "").strip().replace(" ", "").lower()


def filter_extraction(entities: Iterable[Mapping[str, Any]], relationships: Iterable[Mapping[str, Any]],
                      vocabulary: Iterable[str]) -> tuple[list[Any], list[Any]]:
    """버릴 엔티티를 버리고, 그 엔티티에 걸린 관계도 버린다.

    버리는 것: (1) 추상구조인데 이름이 통제 어휘에 없는 엔티티(규칙 9), (2) 유형이 ENTITY_TYPES 밖인 엔티티
    (`Other`, `추상structure` 같은 변형 포함). 지침은 "맞는 유형이 없으면 뽑지 않는다"이고, (2)를 남기면
    유형 이름만 비틀어 (1)을 빠져나간 목록 밖 추상구조가 그래프에 들어간다(T-413 실측: qwen3.5:9b가 `추상structure`).

    엔티티는 LightRAG 모양(entity_name/entity_type)이나 LLM JSON 모양(name/type), 관계는 src_id/tgt_id나
    source/target 모양을 받는다. 이름·유형은 LightRAG 정규화 뒤 비교한다. 같은 이름이 남긴 엔티티로도 있으면
    관계는 버리지 않는다. 입력은 바꾸지 않는다.
    """
    allowed = {_norm_name(v) for v in vocabulary}
    abstract = _norm_type(TAG_ENTITY_TYPE)
    known_types = {_norm_type(t) for t in ENTITY_TYPES}
    kept: list[Any] = []
    kept_names: set[str] = set()
    dropped: set[str] = set()
    for e in entities:
        name = _norm_name(_get(e, "entity_name", "name"))
        etype = _norm_type(_get(e, "entity_type", "type"))
        if etype not in known_types or (etype == abstract and name not in allowed):
            dropped.add(name)
        else:
            kept.append(e)
            kept_names.add(name)
    dropped -= kept_names
    rels = [
        r for r in relationships
        if _norm_name(_get(r, "src_id", "source")) not in dropped
        and _norm_name(_get(r, "tgt_id", "target")) not in dropped
    ]
    return kept, rels


# --- 예시 베낌 거름(T-233) ---
# T-210 실측: GGUF 모델이 프롬프트 예시의 엔티티(입력에 없는 '결정석' 등)나 설명 문장을 그대로 옮겨 쓰는 일이 1~2건.

def _flat(s: Any) -> str:
    return "".join(str(s or "").split())


def example_bodies(prompt: str = DEFAULT_PROMPT) -> list[dict[str, list[dict[str, str]]]]:
    """추출 프롬프트 예시의 출력 JSON들({"entities", "relationships"}). 프롬프트에 들어가는 글에서 그대로 읽는다."""
    return [json.loads(ex.split("출력:\n", 1)[1]) for ex in _examples(prompt)]


def filter_example_copies(text: str, entities: Iterable[Mapping[str, Any]],
                          relationships: Iterable[Mapping[str, Any]],
                          prompt: str = DEFAULT_PROMPT) -> tuple[list[Any], list[Any], list[str]]:
    """프롬프트 예시를 베낀 엔티티·관계를 버린다. 반환: (남은 엔티티, 남은 관계, 버린 엔티티 이름).

    버리는 것: (1) 이름이 예시 게임 개념(추상구조 제외)과 같은데 입력 글에 없는 엔티티,
    (2) 설명이 예시 설명과 글자(공백 무시)까지 같은데 그 설명이 입력 글에 없는 엔티티·관계,
    (3) 버린 엔티티에 걸린 관계. 추상구조 라벨은 통제 어휘라 이름만으로는 베낌으로 보지 않는다.
    비교는 공백을 지운 글자로 한다. 입력은 바꾸지 않는다."""
    abstract = _norm_type(TAG_ENTITY_TYPE)
    bodies = example_bodies(prompt)
    ex_names = {_flat(_norm_name(e["name"])) for b in bodies for e in b["entities"] if _norm_type(e["type"]) != abstract}
    ex_descs = {_flat(x["description"]) for b in bodies for x in b["entities"] + b["relationships"]}
    flat_text = _flat(text)

    def copied_desc(obj: Mapping[str, Any]) -> bool:
        d = _flat(_get(obj, "description"))
        return bool(d) and d in ex_descs and d not in flat_text

    kept: list[Any] = []
    kept_names: set[str] = set()
    dropped: list[str] = []
    for e in entities:
        name = _norm_name(_get(e, "entity_name", "name"))
        fname = _flat(name)
        if (fname in ex_names and fname not in flat_text) or copied_desc(e):
            if name not in dropped:
                dropped.append(name)
        else:
            kept.append(e)
            kept_names.add(name)
    gone = set(dropped) - kept_names
    rels = [
        r for r in relationships
        if not copied_desc(r)
        and _norm_name(_get(r, "src_id", "source")) not in gone
        and _norm_name(_get(r, "tgt_id", "target")) not in gone
    ]
    return kept, rels, [n for n in dropped if n in gone]


# --- 2단계 추출: 게임시스템마다 태그 연결만 따로 묻기(T-233) ---
# T-210까지: 한 번의 추출 호출로는 게임시스템 연결률이 45%가 한계(관문 70%). 1단계(위 추출, 판본 그대로)가 뽑은
# 게임시스템 엔티티마다 짧은 프롬프트로 "이 개념의 구조가 통제 어휘 중 무엇과 맞는지, 입력 글만 근거로"를 묻고,
# 확신(confidence)이 문턱 이상이고 근거 구절이 입력 글에 그대로 있는 답만 추상구조 관계로 더한다.
# 규칙 9: 라벨 목록은 tag_lines(=vocabulary_tags) 하나에서 만들고, 목록 밖 라벨은 버린다.
# 예시는 넣지 않는다(예시 베낌을 새로 만들지 않게). 맥 밤 시간창의 인덱싱 전용이라 호버(규칙 8)와 상관없다.

TAG_LINK_TYPES: tuple[str, ...] = ("게임시스템",)  # 관문 분모(ab_extract SYSTEM_TYPE)와 같은 유형만 묻는다
TAG_LINK_THRESHOLD = 0.7
TAG_LINK_MAX = 2  # 개념당 태그 수 상한(v2 관계 규칙의 "1~2개"와 같음)
TAG_LINK_MARK = "[태그 연결]"  # system 프롬프트 첫머리 표지(테스트 가짜 Ollama가 이걸로 2단계 요청을 알아본다)
TAG_LINK_KEYWORDS = "추상구조"

# 2단계 프롬프트 판본(T-236). v1 = T-233 그대로. v2(운영 기본) = 근거 구절이 "그 개념 자체"의 규칙이어야 한다는
# 규칙 + 답마다 subject(근거 구절이 규칙을 말하는 대상 이름)를 받아, subject가 물은 개념(이름·별칭)과 맞을 때만 쓴다.
# T-233 원답은 같은 근거 구절을 여러 개념에 붙였다(guide-456: 한 구절로 네 개념에 "한시적 배율 효과"). 원답에는
# 구절이 누구 이야기인지 정보가 없어 오프라인 규칙(구절 주인 하나·개념 이름 근접)으로는 관문을 지키며 거를 수 없었다.
# 밤 실측(2026-12-09, tools.ab_extract --steps two --tag-prompt v2 --reuse-step1): 2단계가 더한 연결의 손 판정
# 정밀도 54% → 76%, 메인 판정("틀린 태그 연결은 없는 연결보다 나쁨")으로 운영 기본을 v2로. EXTRACT_TAG_PROMPT=v1이면 끈다.
# v3(T-245) = v2 + 아이템·표 줄 규칙: 표의 이름 칸 다음 효과 칸은 그 이름의 규칙이고, 아이템·재화를 쓸 때 생기는 효과(정해진 시간 동안
# 배율이 붙음, 확률로 옵션이 바뀜, 횟수가 줄거나 복구됨)도 그 개념의 규칙이라는 줄을 더한다. T-240 wide 실측에서 2단계 v2는
# 고정본 guide-418(소비 아이템 표)의 "익스트림 골드: 30분간 경험치 획득량 10% 증가"에도 빈 목록을 냈다. 스위치로만 둔다.
# 실측(2026-12-12 새벽, 고정본만, wide·retype·verify-all·두 호출 일치): 확인 v2와 쓰면 손 표시 분모 11/27(확인이 거의 다 버림),
# 확인 v3·subject strict와 쓰면 19/27(70%)·규칙 청크 16/17이지만 정밀도 38/48(79%)로 관문 미달. 확인 전(keep) 2단계 몫 정밀도가
# 약 60%라 더한 연결의 질이 낮다. 홀드아웃은 아직 다 못 쟀다(EVAL_LOG "추출 고정본 재현율").
TAG_PROMPT_VARIANTS = ("v1", "v2", "v3")
DEFAULT_TAG_PROMPT = "v2"


def tag_link_system_prompt(graph: Mapping[str, Any], variant: str = DEFAULT_TAG_PROMPT) -> str:
    """2단계 system 프롬프트: 개념 하나 → 맞는 통제 어휘 라벨 0~2개(JSON). variant는 TAG_PROMPT_VARIANTS."""
    if variant not in TAG_PROMPT_VARIANTS:
        raise ValueError(f"태그 연결 프롬프트 판본은 {', '.join(TAG_PROMPT_VARIANTS)} 중 하나예요: {variant!r}")
    v2 = variant in ("v2", "v3")
    v3 = variant == "v3"
    return "\n".join([
        f"{TAG_LINK_MARK} 너는 메이플스토리 문서의 게임 개념 하나가 아래 [통제 어휘] 구조 중 무엇과 맞는지 고른다.",
        "근거는 [입력] 글뿐이다. 입력이 그 개념의 규칙·조건·비용·제한을 직접 말할 때만 고른다. 게임 지식으로 짐작하지 않는다.",
        *([
            "근거 구절은 [개념] 자체의 규칙을 말해야 한다. 같은 글에 나온 다른 콘텐츠·아이템·시스템의 규칙이면 고르지 않는다.",
            "[입력]이 [개념]을 이름만 나열하고 규칙을 말하지 않으면 빈 목록을 낸다.",
        ] if v2 else []),
        *([
            "표에서 [개념] 이름 칸 바로 다음의 설명·효과 칸은 [개념] 자체의 규칙이다.",
            "아이템·재화를 쓰거나 얻을 때 생기는 일(정해진 시간 동안 수치가 늘어남, 확률로 옵션이 바뀜, 횟수가 줄거나 복구됨, 조건을 넘어야 씀)도 [개념]의 규칙이다.",
        ] if v3 else []),
        f"라벨은 목록에 있는 글자 그대로 쓰고 0~{TAG_LINK_MAX}개만 고른다. 맞는 것이 없으면 빈 목록을 낸다.",
        "confidence는 0~1 사이 숫자(입력이 그 구조를 분명히 말하면 0.9 이상, 짐작이면 0.5 이하).",
        "evidence는 그렇게 판단한 입력 구절을 한 글자도 바꾸지 않고 옮긴다(60자 이내).",
        *([
            "subject는 그 evidence 구절이 규칙을 말하는 대상의 이름을 입력에 쓰인 글자 그대로 쓴다. [개념]이 아니면 그 답을 내지 않는다.",
            'JSON 객체 하나만 출력한다: {"tags": [{"label": "...", "confidence": 0.0, "evidence": "...", "subject": "..."}]}',
        ] if v2 else [
            'JSON 객체 하나만 출력한다: {"tags": [{"label": "...", "confidence": 0.0, "evidence": "..."}]}',
        ]),
        "",
        "[통제 어휘]",
        *tag_lines(graph.get("tags", [])),
    ])


def concept_names(name: str, graph: Mapping[str, Any]) -> list[str]:
    """물은 개념의 이름들: 그 이름 + (공통 그래프 노드 라벨·별칭과 공백 무시로 같으면) 그 노드의 라벨·별칭.

    v2 subject 확인에 쓴다. 그래프에 없는 개념은 이름 하나."""
    key = _flat(_norm_name(name))
    out = [str(name)]
    for n in graph.get("nodes", []):
        names = [n.get("label")] + list(n.get("aliases") or [])
        if any(_flat(_norm_name(x)) == key for x in names if x):
            out += [str(x) for x in names if x and str(x) not in out]
    return out


# subject 맞추기(T-240). contain = subject가 개념 이름을 품거나 그 안에 들면 맞음(T-236~T-238). strict = 공백 무시로 같거나,
# subject 안에 개념 이름이 낱말로(앞뒤가 글 끝·공백·문장부호)들 때(하위 항목: "V 매트릭스 포인트" → V 매트릭스, "몬스터파크
# 익스트림" → 몬스터파크), 또는 개념 이름이 subject에 일반 꼬리말(강화·시스템·콘텐츠)만 붙인 것일 때("스타포스" → 스타포스 강화)만
# 맞음. contain은 글자만 겹쳐도 통과해 "무릉도장 포인트샵"에 무릉도장 규칙이(T-238 홀드아웃), 재화 "메소"에 "메소마켓" 규칙이
# (T-240 고정본 wide) 붙었다. 상점·거래소는 그 이름 앞부분 개념의 일부가 아니라 따로 있는 시설이다. 게임시스템만 물을 때(system)는
# strict가 고정본에서 바뀌는 것이 없고 홀드아웃에서 맞는 연결 하나("어빌리티" → 어빌리티 재설정)를 버려 기본은 contain, wide와 같이 쓴다.
SUBJECT_MATCH_MODES = ("contain", "strict")
DEFAULT_SUBJECT_MATCH = "contain"
_GENERIC_SUFFIXES = ("강화", "시스템", "콘텐츠", "컨텐츠")
_WORD_EDGE = r"[\s,·/()\[\]:]"


def _word_in(name: str, subject: str) -> bool:
    """name이 subject 안에 낱말로 드는지. 이름 글자 사이 공백은 있어도 없어도 된다."""
    chars = [re.escape(c) for c in "".join(name.split())]
    if not chars:
        return False
    pat = rf"(?:^|{_WORD_EDGE})" + r"\s*".join(chars) + rf"(?:$|{_WORD_EDGE})"
    return re.search(pat, subject) is not None


def subject_matches(subject: Any, names: Iterable[str], mode: str = DEFAULT_SUBJECT_MATCH) -> bool:
    """subject(공백 무시)가 개념 이름과 맞는지(mode는 SUBJECT_MATCH_MODES). 빈 subject는 안 맞음."""
    if mode not in SUBJECT_MATCH_MODES:
        raise ValueError(f"subject 맞추기는 {', '.join(SUBJECT_MATCH_MODES)} 중 하나예요: {mode!r}")
    raw = _norm_name(subject)
    s = _flat(raw)
    if not s:
        return False
    for x in names:
        n = _flat(_norm_name(x))
        if not n:
            continue
        if mode == "contain":
            if n in s or s in n:
                return True
        elif s == n or _word_in(n, raw) or (n.startswith(s) and n[len(s):] in _GENERIC_SUFFIXES):
            return True
    return False


def retype_unknown_abstract(entities: Iterable[Mapping[str, Any]], vocabulary: Iterable[str],
                            text: str) -> list[Any]:
    """목록 밖 추상구조 중 이름이 입력 글에 그대로 있는 엔티티를 게임시스템으로 바꾼 엔티티 목록(T-245, 입력은 바꾸지 않음).

    1단계가 글에 나온 게임 개념(guide-387 "파티", guide-407 "공격대")을 추상구조 유형으로 내면 filter_extraction이 목록 밖
    추상구조로 버려 2단계가 묻지 못했다. 통제 어휘 라벨인 추상구조와 글에 없는 이름(지어낸 구조 이름)은 그대로 둔다
    (그대로 버려진다, 규칙 9). 스위치(--retype on)로만 쓴다."""
    vocab = {_norm_name(v) for v in vocabulary}
    abstract = _norm_type(TAG_ENTITY_TYPE)
    flat_text = _flat(text)
    out: list[Any] = []
    for e in entities:
        name = _norm_name(_get(e, "entity_name", "name"))
        if (_norm_type(_get(e, "entity_type", "type")) == abstract and name and name not in vocab
                and _flat(name) in flat_text):
            e = dict(e)
            e["entity_type" if "entity_type" in e else "type"] = "게임시스템"
        out.append(e)
    return out


# 개념이 나온 줄 단서(T-246, 스위치). 2단계가 같은 청크의 다른 소제목 아래 규칙을 근거로 고르는 일이 있었다(고정본 guide-458:
# "보스 파티 모집"을 물었는데 위 절의 "캐릭터당 일주일에 최대 12개의 주간 보스" 구절을 냄). 이름이 나온 줄과 그다음 줄을 따로 보여
# 그 개념의 절을 먼저 보게 한다. 근거 거름(원문에 그대로 있음·subject 확인)은 그대로다.
NAME_LINES_MAX = 8


def name_lines(text: str, name: str, limit: int = NAME_LINES_MAX) -> list[str]:
    """name(공백 무시)이 나오는 줄과 그다음 비지 않은 줄(표·목록에서 이름 줄 다음 설명 줄)을 글 순서대로, 겹치지 않게 limit줄까지."""
    key = _flat(_norm_name(name))
    lines = [x.strip() for x in str(text or "").splitlines() if x.strip()]
    if not key:
        return []
    pick: list[int] = []
    for i, line in enumerate(lines):
        if key in _flat(line):
            pick += [j for j in (i, i + 1) if j < len(lines) and j not in pick]
    return [lines[j] for j in sorted(pick)][:limit]


def tag_link_user(text: str, entity: Mapping[str, Any], with_name_lines: bool = False) -> str:
    """2단계 user 글: 청크 원문 + 물을 개념(이름·유형·1단계 설명). with_name_lines(T-246)면 개념 이름이 나온 줄을 덧붙인다."""
    name = _get(entity, "name", "entity_name") or ""
    etype = _get(entity, "type", "entity_type") or ""
    desc = _get(entity, "description") or ""
    hint = name_lines(text, str(name)) if with_name_lines else []
    return "\n".join([
        "[입력]", str(text), "",
        f"[개념] {name} ({etype})" + (f": {desc}" if desc else ""),
        "(개념 설명은 1단계 추출이 쓴 참고일 뿐이다. 근거는 [입력]에서만 찾는다.)",
        *(["", "[개념이 나온 줄] (근거는 이 줄들이 속한 절에서 먼저 찾는다. 다른 절의 규칙은 [개념]의 규칙이 아니다)", *hint]
          if hint else []),
    ])


# 놓친 게임시스템 다시 묻기(gleaning, T-246, 스위치). 1단계가 글이 규칙을 직접 말하는 게임시스템을 아예 뽑지 않으면(고정본 patch-746
# "데일리 기프트 개편" 절, patch-799 흔적 복구) 2단계가 물을 대상이 없다. LightRAG의 gleaning(빠진 엔티티를 한 번 더 묻기)처럼
# 1단계 뒤 한 번 더 묻되, 이름이 글에 그대로 있고 근거 구절이 원문에 그대로 있는 것만, 이미 뽑은 이름은 빼고 GLEAN_MAX개까지
# 게임시스템으로 더한다. 더한 개념은 2단계 태그 연결·확인을 똑같이 거친다(규칙 1·9: 태그는 2단계에서만, 목록 밖은 버림).
GLEAN_MARK = "[빠진 게임시스템]"  # system 프롬프트 첫머리 표지(테스트 가짜 Ollama가 알아본다)
GLEAN_MAX = 3


def glean_system_prompt() -> str:
    """놓친 게임시스템 다시 묻기 system 프롬프트(T-246). 태그 목록은 넣지 않는다(태그는 2단계가 고른다)."""
    return "\n".join([
        f"{GLEAN_MARK} 너는 메이플스토리 문서에서 앞선 추출이 빠뜨린 게임시스템을 찾는다.",
        "근거는 [입력] 글뿐이다. 글이 그 시스템의 규칙·작동 방식(조건, 한도, 확률, 횟수, 기간, 쌓이는 보상, 해금, 비용)을 직접 말할 때만 고른다.",
        "[이미 뽑은 개념]에 있는 것과 그 일부·하위 항목은 고르지 않는다.",
        "이름만 나오거나 목차·보상 목록·UI 버튼·지역 이름 줄에만 나오면 고르지 않는다. 게임 지식으로 짐작하지 않는다.",
        "name은 입력에 쓰인 글자 그대로 쓴다(그 시스템을 다루는 제목·소제목의 이름을 먼저).",
        "evidence는 그 규칙을 말하는 입력 구절을 한 글자도 바꾸지 않고 옮긴다(60자 이내).",
        f"0~{GLEAN_MAX}개만 고르고, 없으면 빈 목록을 낸다.",
        'JSON 객체 하나만 출력한다: {"systems": [{"name": "...", "evidence": "..."}]}',
    ])


def glean_user(text: str, names: Iterable[str]) -> str:
    """놓친 게임시스템 user 글: 청크 원문 + 이미 뽑은 개념 이름."""
    got = [str(n) for n in names if str(n or "").strip()]
    return "\n".join(["[입력]", str(text), "", "[이미 뽑은 개념]", ", ".join(got) if got else "(없음)"])


def parse_glean(content: str) -> list[dict[str, str]]:
    """놓친 게임시스템 응답 → [{"name", "evidence"}](모양만 맞춘 원본). JSON이 아니면 ValueError."""
    raw = str(content or "").strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("JSON 객체가 없어요")
    data = json.loads(m.group(0))
    items = data.get("systems") if isinstance(data, Mapping) else None
    if not isinstance(items, list):
        raise ValueError("systems 목록이 없어요")
    return [{"name": str(x.get("name") or ""), "evidence": str(x.get("evidence") or "")}
            for x in items if isinstance(x, Mapping)]


def glean_entities(items: Iterable[Mapping[str, Any]], text: str, entities: Iterable[Mapping[str, Any]],
                   vocabulary: Iterable[str], limit: int = GLEAN_MAX) -> list[dict[str, str]]:
    """parse_glean 결과에서 더할 게임시스템 엔티티: 이름과 근거 구절이 원문에 공백 무시로 그대로 있고, 통제 어휘 라벨이 아니고,
    이미 뽑은 엔티티 이름(공백 무시)과 같지 않은 것만, 이름 하나에 한 번, limit개까지. 설명은 근거 구절."""
    flat_text = _flat(text)
    seen = {_flat(_norm_name(_get(e, "entity_name", "name"))) for e in entities}
    vocab = {_flat(_norm_name(v)) for v in vocabulary}
    out: list[dict[str, str]] = []
    for x in items:
        name = _norm_name(x.get("name"))
        key, ev = _flat(name), _flat(x.get("evidence"))
        if not key or not ev or key in seen or key in vocab or key not in flat_text or ev not in flat_text:
            continue
        seen.add(key)
        out.append({"name": name, "type": "게임시스템", "description": str(x.get("evidence") or "").strip()})
        if len(out) >= limit:
            break
    return out


# 2단계로 물을 개념 범위(T-240). system = 게임시스템만(T-233~T-238). wide = 게임시스템 + 다른 게임 개념 유형(아이템·지역·보스·재화)
# 중 입력 글에서 규칙처럼 쓰인 것(rule_mention). T-238 실측에서 파티퀘스트·무릉도장처럼 1단계가 아이템·지역으로 뽑은 개념은
# 규칙을 글이 말해도 2단계가 묻지 않아 태그 연결이 없었다. 목록만 나열된 이름(보상표의 아이템, 지역 이름 줄)까지 다 물으면
# 청크당 호출이 몇 배로 늘어 싼 거름을 둔다. 실측(2026-12-12, verify-all 확인 v2·두 호출 일치·subject strict): 맞는 연결
# 고정본 19 → 25·홀드아웃 35 → 38, 틀린 연결 3 → 5·3 → 7(정밀도 83%·84%). 더한 몫의 정밀도가 9/15(60%)이고 관문의 맞는 연결률
# (게임시스템 분모)은 그대로이며 청크당 약 65초 더 들어 기본은 system. contain이면 고정본 정밀도 76%("메소"에 메소마켓 규칙).
TAG_LINK_TYPE_MODES = ("system", "wide")
DEFAULT_TAG_LINK_TYPES = "system"
TAG_LINK_WIDE_TYPES: tuple[str, ...] = ("아이템", "지역", "재화")
# 규칙 문장 표지: 조건·한도·확률·해금·시간을 말할 때 쓰는 말. 숫자만으로는 세지 않는다(보상표·수량 줄이 많아서).
# 증가·감소는 넣지 않는다(패치 노트의 수치 조정 줄 "체력이 감소됩니다"가 규칙이 아닌데 많다)
_RULE_WORDS = ("이상", "이하", "미만", "초과", "까지", "최대", "최소", "확률", "가능", "불가", "필요", "제한", "초기화",
               "공유", "해금", "오픈", "입장", "소모", "횟수", "매일", "매주", "일주일", "하루", "1일", "기간", "파괴",
               "분간", "동안")


def rule_mention(text: str, name: str) -> bool:
    """name(공백 무시)이 나오는 줄이나 그다음 줄(표에서 이름 칸 다음 설명 칸)에 규칙 표지(_RULE_WORDS)가 있는지.
    wide 거름(T-240)."""
    key = _flat(_norm_name(name))
    if not key:
        return False
    lines = [_flat(x) for x in str(text or "").splitlines() if x.strip()]
    for i, line in enumerate(lines):
        if key in line and any(w in "".join(lines[i:i + 2]) for w in _RULE_WORDS):
            return True
    return False


def tag_link_targets(entities: Iterable[Mapping[str, Any]],
                     relationships: Iterable[Mapping[str, Any]], vocabulary: Iterable[str],
                     types: str = DEFAULT_TAG_LINK_TYPES, text: str = "") -> list[dict[str, Any]]:
    """2단계로 물을 개념: filter_extraction 뒤 남은 TAG_LINK_TYPES 엔티티(정규화 이름 하나로, 먼저 나온 것).

    types="wide"(T-240)면 TAG_LINK_WIDE_TYPES 엔티티도 묻되, 입력 글(text)에서 규칙처럼 쓰인 것(rule_mention)만.
    게임시스템 개념을 먼저, 그다음 넓힌 유형을 나온 순서로 둔다(system 결과가 wide 결과의 앞부분과 같게)."""
    if types not in TAG_LINK_TYPE_MODES:
        raise ValueError(f"태그 연결 개념 범위는 {', '.join(TAG_LINK_TYPE_MODES)} 중 하나예요: {types!r}")
    kept, _ = filter_extraction(entities, relationships, vocabulary)
    want = {_norm_type(t) for t in TAG_LINK_TYPES}
    wide = {_norm_type(t) for t in TAG_LINK_WIDE_TYPES} if types == "wide" else set()
    out: list[dict[str, Any]] = []
    extra: list[dict[str, Any]] = []
    seen: set[str] = set()
    for e in kept:
        name = _norm_name(_get(e, "entity_name", "name"))
        if name and _norm_type(_get(e, "entity_type", "type")) in want and name not in seen:
            seen.add(name)
            out.append({"name": name, "type": str(_get(e, "entity_type", "type")),
                        "description": str(_get(e, "description") or "")})
    for e in kept:
        name = _norm_name(_get(e, "entity_name", "name"))
        if (name and name not in seen and _norm_type(_get(e, "entity_type", "type")) in wide
                and rule_mention(text, name)):
            seen.add(name)
            extra.append({"name": name, "type": str(_get(e, "entity_type", "type")),
                          "description": str(_get(e, "description") or "")})
    return out + extra


def parse_tag_links(content: str) -> list[dict[str, Any]]:
    """2단계 응답 → [{"label", "confidence", "evidence"}](모양만 맞춘 원본, 거르기 전). JSON이 아니면 ValueError.

    {"tags": [...]} 말고 맨 배열이나 {"labels": [...]}도 받는다. confidence가 숫자가 아니면 0으로 본다.
    코드 펜스(```json ... ```)가 있으면 그 안부터 읽는다. 답에 subject(v2)가 있으면 함께 넘긴다."""
    s = (content or "").strip()
    data: Any = None
    # 코드 펜스 안을 먼저 읽는다(T-236): 펜스 뒤에 대괄호·중괄호가 든 설명을 붙인 답(patch-806 퀵패스)도 그대로 읽게
    fenced = [m.strip() for m in re.findall(r"```(?:json|JSON)?\s*(.*?)```", s, flags=re.S)]
    brace_start, brace_end = s.find("{"), s.rfind("}")
    for cand in (*fenced, s, s[s.find("["):s.rfind("]") + 1] if "[" in s else "",
                 s[brace_start:brace_end + 1] if 0 <= brace_start < brace_end else ""):
        if not cand:
            continue
        try:
            data = json.loads(cand)
            break
        except ValueError:
            continue
    else:
        raise ValueError("태그 연결 응답이 JSON이 아니에요.")
    items = data if isinstance(data, list) else (data.get("tags") or data.get("labels") or []) if isinstance(data, dict) else []
    if not isinstance(items, list):
        raise ValueError("태그 연결 응답에 tags 배열이 없어요.")
    out = []
    for it in items:
        if isinstance(it, str):
            it = {"label": it}
        if not isinstance(it, dict):
            continue
        try:
            conf = float(it.get("confidence"))
        except (TypeError, ValueError):
            conf = 0.0
        item = {"label": str(it.get("label") or "").strip(), "confidence": conf,
                "evidence": str(it.get("evidence") or "").strip()}
        if "subject" in it:  # v2 프롬프트 답에만 있다
            item["subject"] = str(it.get("subject") or "").strip()
        out.append(item)
    return out


def select_tag_links(items: Iterable[Mapping[str, Any]], text: str, vocabulary: Iterable[str],
                     threshold: float = TAG_LINK_THRESHOLD, max_tags: int = TAG_LINK_MAX,
                     require_evidence: bool = True,
                     subject_names: Iterable[str] | None = None,
                     subject_mode: str = DEFAULT_SUBJECT_MATCH) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """parse_tag_links 결과에서 쓸 것만: 통제 어휘 라벨(규칙 9) · confidence ≥ threshold ·
    (require_evidence면) evidence가 입력 글에 공백 무시 그대로 있음 ·
    (subject_names를 주면, v2 프롬프트) 답의 subject가 그 개념 이름(concept_names)과 맞음(subject_matches, subject_mode).
    같은 라벨은 한 번, confidence 높은 순 max_tags개.
    반환: (고른 것 [{"label"(통제 어휘 원래 글자), "confidence", "evidence"}], 버린 이유별 수)."""
    labels = {_flat(_norm_name(v)): v for v in vocabulary}
    flat_text = _flat(text)
    names = list(subject_names) if subject_names is not None else None
    why = {"outside": 0, "low": 0, "evidence": 0, "subject": 0, "dup": 0, "over": 0}
    ok: list[dict[str, Any]] = []
    for it in sorted(items, key=lambda x: -float(x.get("confidence") or 0)):
        label = labels.get(_flat(_norm_name(it.get("label"))))
        if label is None:
            why["outside"] += 1
        elif float(it.get("confidence") or 0) < threshold:
            why["low"] += 1
        elif require_evidence and (not _flat(it.get("evidence")) or _flat(it.get("evidence")) not in flat_text):
            why["evidence"] += 1
        elif names is not None and not subject_matches(it.get("subject"), names, subject_mode):
            why["subject"] += 1
        elif any(x["label"] == label for x in ok):
            why["dup"] += 1
        elif len(ok) >= max_tags:
            why["over"] += 1
        else:
            ok.append({"label": label, "confidence": float(it["confidence"]), "evidence": str(it.get("evidence") or "")})
    return ok, why


def tag_link_additions(entity_name: str, selected: Iterable[Mapping[str, Any]],
                       graph: Mapping[str, Any]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """고른 태그 → 1단계 결과에 더할 (추상구조 엔티티, 관계)(LLM JSON 모양). 관계 설명은 근거 구절."""
    desc = {t["label"]: t.get("desc") or "" for t in vocabulary_tags(graph.get("tags", []))}
    ents, rels = [], []
    for s in selected:
        ents.append({"name": s["label"], "type": TAG_ENTITY_TYPE, "description": desc.get(s["label"], "")})
        rels.append({"source": entity_name, "target": s["label"], "keywords": TAG_LINK_KEYWORDS,
                     "description": s.get("evidence") or ""})
    return ents, rels


def merge_tag_links(entities: Iterable[Mapping[str, Any]], relationships: Iterable[Mapping[str, Any]],
                    add_entities: Iterable[Mapping[str, Any]],
                    add_relationships: Iterable[Mapping[str, Any]]) -> tuple[list[Any], list[Any], int]:
    """1단계 결과에 2단계 추가분을 겹치지 않게 붙인다(운영 워커용). 반환: (엔티티, 관계, 새로 붙인 관계 수).

    이미 있는 이름(정규화)의 엔티티는 다시 넣지 않고, 같은 두 이름 사이(방향 무시) 관계가 이미 있으면 관계도 넣지 않는다.
    하네스(tools.ab_extract)는 원본 그대로 더해 지표를 내지만, 연결 여부(관계 있음)는 이 거름으로 바뀌지 않는다."""
    ents, rels = list(entities), list(relationships)
    names = {_norm_name(_get(e, "entity_name", "name")) for e in ents}
    pairs = {frozenset((_norm_name(_get(r, "src_id", "source")), _norm_name(_get(r, "tgt_id", "target")))) for r in rels}
    added = 0
    for e in add_entities:
        n = _norm_name(_get(e, "entity_name", "name"))
        if n and n not in names:
            names.add(n)
            ents.append(dict(e))
    for r in add_relationships:
        pair = frozenset((_norm_name(_get(r, "src_id", "source")), _norm_name(_get(r, "tgt_id", "target"))))
        if pair not in pairs:
            pairs.add(pair)
            rels.append(dict(r))
            added += 1
    return ents, rels, added


# --- 1단계 태그 관계 확인(T-238) ---
# T-236 밤 실측: 2단계 v2 결과 전체의 손 판정 정밀도 31/45(69%) 중 틀린 14개 가운데 9개가 1단계(추출 한 번)가 직접 만든
# 게임 개념 → 추상구조 관계였다(같은 청크의 다른 개념 이야기를 근거로 씀, 행사 진행 기간을 시간대·기간 한도로 봄).
# 1단계 관계에는 근거 구절도 대상(subject)도 없어 2단계 v2처럼 거를 수 없으니, 관계마다 짧은 확인 호출을 한 번 더 한다:
# "이 개념 자체의 규칙이 이 구조와 맞는지, 근거 구절과 그 구절의 대상은 무엇인지". ok이고 확신이 문턱 이상이고 근거가
# 입력에 그대로 있고 subject가 그 개념(이름·별칭)과 맞을 때만 관계를 남긴다. 확인을 못 하면(응답이 JSON이 아님 등) 버린다
# (틀린 태그 연결은 없는 연결보다 나쁘다, T-236 메인 판정).
# 판본: keep = 1단계 관계 그대로(T-233·T-236), verify = 위 확인, drop = 1단계 태그 관계를 모두 버리고 2단계만,
# verify-all = verify에 더해 2단계 v2가 고른 연결도 같은 확인을 거친다(2단계 v2 몫 정밀도 76%를 받치려고).
# 실측(2026-12-09, 고정본 20 + 홀드아웃 20청크, 손 판정 미판정 0): keep 70% → verify-all(확인 v2) 90%(고정본 86%·홀드아웃
# 92%), 맞는 연결이 있는 게임시스템 38 → 29/108, 틀린 연결 29 → 6. 정밀도 관문(≥ 80%)을 두 셋 모두 넘은 조합은 verify-all뿐이라
# 운영 기본을 verify-all로(EXTRACT_STEP1_TAGS=keep이면 T-236 그대로). 확인 호출만큼 청크당 약 45초 더 든다.
STEP1_TAG_MODES = ("keep", "verify", "drop", "verify-all")
DEFAULT_STEP1_TAGS = "verify-all"
TAG_VERIFY_MARK = "[태그 확인]"  # system 프롬프트 첫머리 표지(테스트 가짜 Ollama가 알아본다)
# 확인 프롬프트 판본(T-238). v1 = 처음 판. 고정본에서 맞는 연결도 많이 버렸다(레벨 달성으로 열리는 기능을 단계적 해금으로
# 안 봄, 하위 항목(초급 던전·15성 이상)을 subject로 써 개념 이름과 안 맞음). v2 = 그 두 가지를 규칙으로 더한 판(운영 기본).
# verify-all 기준 v1 → v2: 정밀도 86% → 90%, 맞는 연결 게임시스템 22 → 29/108. EXTRACT_VERIFY_PROMPT=v1이면 처음 판.
# v3(T-240) = v2 규칙에 답 순서를 바꾼 판: 근거 구절(evidence)과 대상(subject)을 먼저 쓰고 ok·확신은 마지막에. v2 답은 ok를 먼저
# 정한 뒤 [구조]와 상관없는 구절을 근거로 옮기는 일이 잦았다(고정본: 버닝 필드 → 한시적 배율 효과에 새벽 시간대 구절, ok false).
# 맞는 연결을 버린 이유의 대부분이 이것이라 "가장 잘 뒷받침하는 구절을 먼저 찾고 판단"하게 하고, [개념]에 딸린 값(단계·포인트·
# 진행도)의 규칙도 [개념]의 규칙으로 본다는 규칙을 더했다. 실측(2026-12-12, verify-all·두 호출 일치): 고정본 맞는 연결 19 → 29·
# 정밀도 86 → 83%, 하지만 홀드아웃은 맞는 연결 35 → 35·틀린 연결 3 → 8(92 → 81%)이라 고정본에 맞춘 이득으로 보고 기본은 v2 그대로.
TAG_VERIFY_VARIANTS = ("v1", "v2", "v3")
DEFAULT_TAG_VERIFY = "v2"


def tag_verify_system_prompt(graph: Mapping[str, Any], variant: str = DEFAULT_TAG_VERIFY) -> str:
    """1단계 태그 관계 확인 system 프롬프트: (개념, 구조 라벨) 하나 → ok·confidence·evidence·subject(JSON)."""
    if variant not in TAG_VERIFY_VARIANTS:
        raise ValueError(f"태그 확인 프롬프트 판본은 {', '.join(TAG_VERIFY_VARIANTS)} 중 하나예요: {variant!r}")
    v2 = variant in ("v2", "v3")
    v3 = variant == "v3"
    return "\n".join([
        f"{TAG_VERIFY_MARK} 너는 메이플스토리 문서에서 뽑은 '게임 개념 → 구조' 연결 하나가 [입력] 글로 뒷받침되는지 확인한다.",
        "근거는 [입력] 글뿐이다. 게임 지식으로 짐작하지 않는다.",
        "[개념] 자체의 규칙·조건·비용·제한이 [구조] 설명과 맞을 때만 ok를 true로 한다.",
        "같은 글에 나온 다른 콘텐츠·아이템·시스템의 규칙이면 false다. [입력]이 [개념]을 이름만 나열하면 false다.",
        "행사·이벤트를 언제까지 진행하는지(진행 기간)는 매일 정해진 시간대나 기간마다 정한 횟수 한도가 아니다.",
        *([
            "[구조] 설명의 핵심만 맞으면 된다. 표 한 줄이나 짧은 안내 문장이어도 [개념]의 규칙이면 ok다.",
            "레벨·전직·퀘스트 같은 앞 단계를 달성해야 [개념]을 쓸 수 있거나, [개념]을 달성해야 다른 기능이 열리면 단계적 해금에 맞는다.",
        ] if v2 else []),
        *([
            "[개념]에 딸린 값(단계·등급·포인트·레벨·진행도)이 어떻게 바뀌고 쓰이는지에 대한 규칙도 [개념]의 규칙이다.",
            "먼저 [입력]에서 [구조] 설명을 가장 잘 뒷받침하는 구절을 찾아 evidence에 옮기고, 그 구절의 대상을 subject에 쓴 뒤,"
            " 마지막에 그 구절이 [개념]의 규칙으로서 [구조]와 맞는지 ok를 정한다.",
        ] if v3 else []),
        "confidence는 0~1 사이 숫자(입력이 분명히 말하면 0.9 이상, 짐작이면 0.5 이하).",
        "evidence는 그렇게 판단한 입력 구절을 한 글자도 바꾸지 않고 옮긴다(60자 이내).",
        "subject는 그 evidence 구절이 규칙을 말하는 대상의 이름을 입력에 쓰인 글자 그대로 쓴다.",
        *([
            "규칙의 대상이 [개념]의 일부(층·난이도·등급·강화 구간·포인트)이면 subject에 [개념] 이름을 쓴다. 다른 콘텐츠·시스템이면 그 이름을 쓴다.",
        ] if v2 else []),
        ('JSON 객체 하나만 출력한다: {"evidence": "...", "subject": "...", "ok": true, "confidence": 0.0}' if v3 else
         'JSON 객체 하나만 출력한다: {"ok": true, "confidence": 0.0, "evidence": "...", "subject": "..."}'),
        "",
        "[통제 어휘]",
        *tag_lines(graph.get("tags", [])),
    ])


def tag_verify_user(text: str, entity_name: str, label: str, graph: Mapping[str, Any]) -> str:
    """확인 user 글: 청크 원문 + 개념 이름 + 구조 라벨과 설명(통제 어휘 desc)."""
    desc = {t["label"]: t.get("desc") or "" for t in vocabulary_tags(graph.get("tags", []))}.get(label, "")
    return "\n".join([
        "[입력]", str(text), "",
        f"[개념] {entity_name}",
        f"[구조] {label}" + (f": {desc}" if desc else ""),
    ])


def step1_tag_relations(entities: Iterable[Mapping[str, Any]], relationships: Iterable[Mapping[str, Any]],
                        vocabulary: Iterable[str]) -> list[tuple[str, str]]:
    """1단계 결과(filter_extraction 뒤)의 게임 개념 → 추상구조 관계 짝 [(개념 정규화 이름, 통제 어휘 라벨)](처음 나온 순서, 중복 하나로).

    한 끝만 통제 어휘 라벨인 관계를 센다(둘 다 라벨이거나 둘 다 아니면 태그 관계가 아님)."""
    labels = {_norm_name(v): v for v in vocabulary}
    _, rels = filter_extraction(entities, relationships, vocabulary)
    out: list[tuple[str, str]] = []
    for r in rels:
        a, b = _norm_name(_get(r, "src_id", "source")), _norm_name(_get(r, "tgt_id", "target"))
        if (a in labels) == (b in labels) or not a or not b:
            continue
        pair = (b, labels[a]) if a in labels else (a, labels[b])
        if pair not in out:
            out.append(pair)
    return out


def parse_tag_verify(content: str) -> dict[str, Any]:
    """확인 응답 → {"ok", "confidence", "evidence", "subject"}. JSON 객체가 아니면 ValueError(코드 펜스 안을 먼저 읽는다)."""
    s = (content or "").strip()
    fenced = [m.strip() for m in re.findall(r"```(?:json|JSON)?\s*(.*?)```", s, flags=re.S)]
    i, j = s.find("{"), s.rfind("}")
    for cand in (*fenced, s, s[i:j + 1] if 0 <= i < j else ""):
        if not cand:
            continue
        try:
            data = json.loads(cand)
        except ValueError:
            continue
        if isinstance(data, dict):
            break
    else:
        raise ValueError("태그 확인 응답이 JSON 객체가 아니에요.")
    try:
        conf = float(data.get("confidence"))
    except (TypeError, ValueError):
        conf = 0.0
    ok = data.get("ok")
    return {"ok": ok is True or str(ok).strip().lower() == "true", "confidence": conf,
            "evidence": str(data.get("evidence") or "").strip(), "subject": str(data.get("subject") or "").strip()}


# 두 호출 일치(T-240): verify-all에서 1단계 관계와 2단계 연결(subject 확인 뒤)이 같은 짝은 두 호출이 따로 같은 연결을 냈으니
# 확인 호출 없이 남긴다. 실측(고정본 + 홀드아웃, 확인 v2): 맞는 연결 +1(고정본 아케인리버 스페셜 컨텐츠, 확인 v2가 버리던 것),
# 틀린 연결 +0, 확인 호출 105 → 88회(청크당 약 8초 덜 듦). 운영 기본 켬(EXTRACT_VERIFY_AGREE=false면 T-238 그대로).
DEFAULT_VERIFY_AGREE = True


def tag_verified(answer: Mapping[str, Any], text: str, names: Iterable[str],
                 threshold: float = TAG_LINK_THRESHOLD, subject_mode: str = DEFAULT_SUBJECT_MATCH) -> str | None:
    """확인 답을 쓸지. 쓰면 None, 아니면 버린 이유(not_ok·low·evidence·subject)."""
    if not answer.get("ok"):
        return "not_ok"
    if float(answer.get("confidence") or 0) < threshold:
        return "low"
    ev = _flat(answer.get("evidence"))
    if not ev or ev not in _flat(text):
        return "evidence"
    if not subject_matches(answer.get("subject"), names, subject_mode):
        return "subject"
    return None


def drop_step1_tag_relations(relationships: Iterable[Mapping[str, Any]], vocabulary: Iterable[str],
                             keep: Iterable[tuple[str, str]] = ()) -> list[Any]:
    """게임 개념 ↔ 통제 어휘 라벨 관계 중 keep(개념 정규화 이름, 라벨)에 없는 것을 뺀 관계 목록. 다른 관계는 그대로."""
    labels = {_norm_name(v): v for v in vocabulary}
    keep_set = {(n, _norm_name(lab)) for n, lab in keep}
    out = []
    for r in relationships:
        a, b = _norm_name(_get(r, "src_id", "source")), _norm_name(_get(r, "tgt_id", "target"))
        if (a in labels) != (b in labels) and a and b:
            pair = (b, a) if a in labels else (a, b)
            if pair not in keep_set:
                continue
        out.append(r)
    return out
