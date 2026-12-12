"""20청크 추출 A/B 하네스(T-413, L1 관문).

청크 20개 × 모델(gemma4:12b, qwen3.5:9b) × thinking(켬, 끔)을 맥 Ollama로 돌려 잰다.
- 파싱 실패율: 운영 파서(parse_extraction)가 실패하거나 요청이 실패(타임아웃 등)한 청크 비율
- 청크당 엔티티·관계 수: 운영 후처리(filter_extraction) 뒤
- 관문 지표(T-236에서 다시 정함, ADR 0006. 연결마다 손 판정 tests/fixtures/ab_extract_tag_labels.json과 대조):
  · 손 판정 정밀도: 결과의 게임 개념 → 태그 연결 중 입력 글이 뒷받침하는 것 ≥ 80%(미판정 연결이 남으면 판정 안 함)
  · 맞는 연결률: 맞는 태그 연결이 있는 게임시스템 비율 ≥ 70%
  · 맞는 연결 청크: 맞는 연결이 하나라도 있는 청크 비율 ≥ 80%(게임시스템을 덜 뽑아 비율만 올리는 것 막기)
- 참고 지표: 게임시스템 연결률·연결 청크(틀린 연결도 셈, T-209~T-233 관문), 전체 연결률(아이템·지역·재화·보스까지 분모, T-413 관문 정의), 그래프 일치(공통 그래프 노드와
  이름이 같은 엔티티의 태그 연결 중 그 노드 tags에 있는 것의 비율, 태그 남발 감시), JSON 모드였던 청크 수
- 청크당 시간(초), 최대 메모리(Ollama /api/ps size와 ollama 프로세스 RSS 합)
- T-412에서 넘어온 확인 거리: Other·목록 밖 유형 비율, 예시 엔티티 베끼기, 시드 이름 사용, 프롬프트 토큰

요청 본문·system 프롬프트·파서·후처리는 운영 워커(app.extract_worker)와 같은 함수를 쓴다(운영 동작 그대로). 운영 워커 기본은 2단계(EXTRACT_STEPS=two, T-233 판정).
Ollama 설정·launchd는 건드리지 않는다. 모델을 바꿀 때만 keep_alive 0으로 내린다(16GB 맥, 한 번에 모델 하나).

실행(server/에서):
    .venv/bin/python -m tools.ab_extract --build-fixture        # 공식 페이지에서 청크 20개 고정본 만들기(네트워크)
    .venv/bin/python -m tools.ab_extract                        # A/B 실행 → ../.tmp/ab-extract/
    .venv/bin/python -m tools.ab_extract --report-only          # 저장한 결과로 표만 다시
    .venv/bin/python -m tools.ab_extract --models gemma4:12b --think off --prompt v2   # v2 프롬프트(T-209), 이어 돌리기
    .venv/bin/python -m tools.ab_extract --models gemma4:12b-it-q4_K_M --think off --prompt v1,v2 --until 06:40  # 밤 시간창
--until이 지나면 새 청크를 시작하지 않고, 맥 연결이 끊기거나 4xx(모델 없음)면 줄을 남기지 않고 멈춘다(이어 돌리기 그대로).
조합 키는 "모델 think=켬끔"이고 v1이 아닌 프롬프트는 " prompt=v2"가 붙는다. 같은 키로 결과 줄이 있는 청크는 건너뛴다.

2단계(T-233): `--steps two`면 청크마다 (1) 지금 추출(--prompt 판본) → (2) 1단계가 뽑은 게임시스템 엔티티마다
짧은 태그 연결 프롬프트(app.extract.tag_link_system_prompt)를 따로 부른다. 줄에는 1단계 원본과 2단계 응답 원본을
모두 남기고(step1Seconds·step2Seconds·step2), 태그 고르기(문턱·근거 구절)와 예시 베낌 거름은 표를 만들 때
계산한다. 그래서 `--report-only --tag-threshold 0.8`처럼 모델 없이 문턱만 바꿔 다시 볼 수 있다.
조합 키에 " steps=two"가 붙는다. 2단계 응답이 JSON이 아니면 그 개념만 연결 없음(청크 파싱 실패로 세지 않음).
    .venv/bin/python -m tools.ab_extract --models gemma4:12b --think off --prompt v1 --steps two --until 06:40

2단계 프롬프트 판본(T-236): `--tag-prompt v2`면 답마다 subject(근거 구절이 말하는 대상)를 받아 물은 개념과 맞을 때만
쓴다(app.extract.select_tag_links subject_names). 조합 키에 " tag=v2"가 붙는다. `--reuse-step1`이면 같은 조합의 v1
2단계 줄에서 1단계 원본을 다시 써 2단계만 부른다(같은 개념으로 비교, 청크당 약 40초). 2단계 표의 "손 판정"은
tests/fixtures/ab_extract_tag_labels.json(범위 안 연결 90개 판정)과 대조한 맞음 비율이고, 판정 없는 연결은 미판정으로 센다.
    .venv/bin/python -m tools.ab_extract --models gemma4:12b --think off --steps two --tag-prompt v2 --reuse-step1 --until 06:40

1단계 태그 관계(T-238, 운영 기본 verify-all + 확인 프롬프트 v2, 명령줄 기본도 같음): `--step1-tags verify`면 1단계가 직접 만든 게임 개념 → 추상구조 관계마다 확인 호출
(app.extract.tag_verify_system_prompt)을 한 번 더 하고, ok·확신·근거 구절·subject가 맞는 관계만 남긴다. `drop`이면 1단계
태그 관계를 모두 버리고 2단계 연결만 쓴다(모델 호출 없음). 조합 키에 " s1=verify"·" s1=drop"이 붙는다. `--reuse-step1`이면
같은 모델·프롬프트·2단계 판본의 keep 줄(1단계·2단계 원본)을 그대로 다시 쓰고 확인 호출만 새로 한다.
    .venv/bin/python -m tools.ab_extract --models gemma4:12b --think off --steps two --tag-prompt v2 --step1-tags verify --reuse-step1
`verify-all`이면 2단계 v2가 고른 연결도 같은 확인을 거친다(verify 줄이 있으면 1단계 확인을 다시 씀). `--verify-prompt v1|v2`는
확인 프롬프트 판본이고 v1이 아니면 조합 키에 " vp=v2"가 붙는다.
재현율(T-240): `--tag-types wide`면 2단계가 게임시스템 말고도 규칙처럼 쓰인 아이템·지역·재화(app.extract.rule_mention)를 묻는다
(조합 키 " types=wide"). `--reuse-step1`이면 keep 줄은 같은 2단계 판본의 system keep 줄에서 1단계 원본과 게임시스템 응답을
다시 쓰고 넓힌 개념만 새로 부른다. 확인 호출은 같은 청크·같은 확인 판본으로 이미 물은 짝이면 그 응답을 다시 쓴다.
`--verify-prompt v3`는 근거 구절을 먼저 쓰고 ok를 마지막에 정하는 확인 판본. 표 계산에만 쓰는 두 선택:
`--subject-match strict`(subject 안에 개념 이름이 낱말로 들 때만, 글자만 겹치면 통과하던 빈틈을 막음), `--agree on|off`(verify-all에서
1단계 관계와 2단계 연결이 같은 짝은 확인 없이 남김, 운영 기본과 같게 on).
    .venv/bin/python -m tools.ab_extract --models gemma4:12b --think off --steps two --tag-prompt v2 --step1-tags keep --tag-types wide --reuse-step1
    .venv/bin/python -m tools.ab_extract --models gemma4:12b --think off --steps two --tag-prompt v2 --step1-tags verify-all --verify-prompt v3 --tag-types wide --reuse-step1
`--fixture`로 다른 청크 고정본(예: tests/fixtures/ab_extract_chunks_holdout.json, 규칙 고를 때 안 본 청크)을 쓴다.
관문 분모(T-242): 표에는 늘 두 맞는 연결률이 같이 나온다. 하나는 1단계가 뽑은 게임시스템 분모(T-236 관문),
다른 하나는 규칙을 말하는 게임시스템 손 표시(tests/fixtures/ab_extract_rule_systems.json, 추출 결과를 보기 전에 표시) 분모다.
`--gate-denominator rule`이면 관문 칸이 손 표시 분모(맞는 연결률 ≥ 70%, 표시 시스템이 있는 청크 중 맞는 연결 청크 ≥ 80%)를 쓴다.
정밀도 ≥ 80%·파싱 조건은 같다. "표시 짝 재현"은 표시한 (시스템, 태그) 짝 중 이름이 맞는 개념이 그 태그로 이어진 수.
`--prompt v3`(T-242)는 1단계가 규칙을 말하는 것만 게임시스템으로 뽑는 기준을 더한 v1이다.
    .venv/bin/python -m tools.ab_extract --report-only --gate-denominator rule [--fixture tests/fixtures/ab_extract_chunks_holdout.json]
고정본 재현율(T-245): `--tag-prompt v3`(표 효과 칸·아이템 효과도 그 개념의 규칙)와 `--retype on`(글에 이름이 있는 목록 밖
추상구조를 게임시스템으로 바꿔 묻기, 조합 키 " retype=on"). `--reuse-step1`이면 통째로 다시 쓸 줄이 없을 때 같은 모델의 아무
2단계 줄에서 1단계 원본만 다시 쓰고, 확인 판본만 바꾸면 같은 2단계 판본·범위·retype의 다른 확인 줄에서 1·2단계 원본을 다시 쓴다.
    .venv/bin/python -m tools.ab_extract --models gemma4:12b --think off --steps two --tag-prompt v3 --tag-types wide --retype on --step1-tags verify-all --verify-prompt v3 --reuse-step1 --gate-denominator rule --subject-match strict
이름 맞추기(T-246): 손 표시 시스템과 추출 개념은 `--name-match strict`(기본)로 맞춘다. 같은 이름·등록된 별칭과 완전 일치하거나,
추출 이름 안에 표시 이름이 낱말 단위로 이어서 들 때만 같은 시스템이다("레벨" ↔ "레벨 차이 보정", "주간 보스" ↔ 별칭 "보스"는 다름).
T-242·T-245 수치는 `--name-match loose`(공백 지우고 한쪽이 다른 쪽을 포함)로 다시 낼 수 있다.
남은 고정본(T-246): `--glean on`은 1단계 뒤 놓친 게임시스템(글이 규칙을 말하는데 안 뽑힌 것)을 한 번 더 묻고 이름·근거가
원문에 그대로 있는 것만 2단계로 묻는다(조합 키 " glean=on"). `--name-lines on`은 2단계 user 글에 개념 이름이 나온 줄을 덧붙인다
(" lines=on"). `--reuse-step1`이면 glean은 끔 줄의 1단계 원본·2단계 응답을 다시 쓰고 새 개념만 묻는다.
    .venv/bin/python -m tools.ab_extract --models gemma4:12b --think off --steps two --glean on --reuse-step1 --gate-denominator rule
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable, Mapping

SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.extract import (  # noqa: E402
    DEFAULT_PROMPT, DEFAULT_STEP1_TAGS, DEFAULT_SUBJECT_MATCH, DEFAULT_VERIFY_AGREE, DEFAULT_TAG_LINK_TYPES, DEFAULT_TAG_PROMPT, ENTITY_TYPES,
    PROMPT_VARIANTS, STEP1_TAG_MODES, SUBJECT_MATCH_MODES, TAG_LINK_TYPE_MODES,
    TAG_LINK_THRESHOLD, TAG_PROMPT_VARIANTS, _examples, _get, _norm_name, _norm_type, build_extraction_config, concept_names,
    DEFAULT_TAG_VERIFY, TAG_VERIFY_VARIANTS, drop_step1_tag_relations, retype_unknown_abstract, glean_entities, glean_system_prompt, glean_user, parse_glean, filter_example_copies, filter_extraction, parse_tag_links, parse_tag_verify,
    select_tag_links, step1_tag_relations, tag_link_additions, tag_link_system_prompt, tag_link_targets, tag_link_user,
    tag_verified, tag_verify_system_prompt, tag_verify_user,
)
from app.seed import TAG_ENTITY_TYPE  # noqa: E402

FIXTURE = SERVER_DIR / "tests" / "fixtures" / "ab_extract_chunks.json"
# 홀드아웃 고정본(T-238): 1단계 태그 관계 처리(keep·verify·drop)를 고를 때 안 본 가이드 20개 첫 청크. 손 판정 표본을 넓히고,
# FIXTURE에서 고른 규칙이 처음 보는 글에서도 정밀도를 지키는지 본다.
HOLDOUT_FIXTURE = SERVER_DIR / "tests" / "fixtures" / "ab_extract_chunks_holdout.json"
HOLDOUT_GUIDE_IDS = (374, 379, 386, 389, 392, 404, 408, 411, 416, 425, 436, 448, 454, 462, 464, 465, 467, 468, 469, 470)
# 2단계 연결 손 판정(T-236): (청크, 개념, 태그) → 입력 글이 그 연결을 뒷받침하는지. 그래프 일치(노드당 태그 1~2개라
# 글이 맞게 말한 다른 구조도 "불일치"로 센다)보다 정밀도를 바로 보려고 둔다. 판정이 없는 연결은 "미판정"으로 따로 센다.
TAG_LABELS = SERVER_DIR / "tests" / "fixtures" / "ab_extract_tag_labels.json"
# 규칙을 말하는 게임시스템 손 표시(T-242): 추출 결과를 보기 전에 청크 원문과 태그 목록만 보고 표시한 (청크, 시스템, 태그).
# --gate-denominator rule이면 관문의 맞는 연결률 분모를 1단계가 뽑은 게임시스템 대신 이 표시로 바꾼다.
RULE_SYSTEMS = SERVER_DIR / "tests" / "fixtures" / "ab_extract_rule_systems.json"
# 표시 시스템 이름 맞추기(T-246): strict = 같은 이름·등록된 별칭과 완전 일치, 또는 추출 이름 안에 표시 이름이 낱말 단위로
# 들어 있을 때만. loose = T-242 표시 파일 matching(공백 지우고 한쪽이 다른 쪽을 포함). 결과를 보기 전에 정해 커밋했다.
NAME_MATCH_MODES = ("strict", "loose")
DEFAULT_NAME_MATCH = "strict"
NAME_WORD_SPLIT = re.compile(r"[\s·・,，/()\[\]{}<>「」『』'\"“”‘’:;!?~\-–—_+&]+")
GATE_DENOMINATORS = ("system", "rule")  # system = 1단계가 뽑은 게임시스템(T-236), rule = 손 표시(T-242)
OUT_DIR = SERVER_DIR.parent / ".tmp" / "ab-extract"
OLLAMA = "http://127.0.0.1:11434"
MODELS = ("gemma4:12b", "qwen3.5:9b")
THINKS = (False, True)
MAX_PARSE_FAIL = 0.05
MIN_LINK_RATE = 0.70  # 맞는 연결률(T-236): 손 판정으로 맞는 태그 연결이 있는 게임시스템 비율. T-209~T-233은 틀린 연결도 셌다
MIN_CHUNK_LINK_RATE = 0.80  # 맞는 연결이 있는 청크 비율(T-236, T-209는 연결 아무거나)
MIN_PRECISION = 0.80  # 손 판정 정밀도(T-236): 결과의 게임 개념 → 태그 연결 중 맞는 것 비율. 미판정이 남으면 관문 판정 안 함
SYSTEM_TYPE = "게임시스템"
STEPS = ("one", "two")  # one = 추출 한 번(T-413~T-210), two = 추출 + 게임시스템마다 태그 연결(T-233)

# ── 청크 고정본(D-5: 공식 출처만) ─────────────────────────
# 가이드 문서 14개는 첫 청크, 패치 노트 6개는 공통 그래프 라벨·별칭이 가장 여러 종류 나오는 청크(같으면 앞 청크).
# 청크는 운영 청크 나누기(chunk_text, 1200자)로 만든다. 전문은 저장하지 않고 고른 청크만 남긴다.
GUIDE_IDS = (377, 387, 394, 396, 397, 405, 407, 412, 413, 414, 418, 456, 458, 463)
PATCH_IDS = (746, 766, 773, 799, 805, 806)
GUIDE_URL = "https://maplestory.nexon.com/Guide/N23GameInformation/Articles/{}"
PATCH_URL = "https://maplestory.nexon.com/News/Update/{}"
GUIDE_CLASS = "guide_content"
PATCH_CLASS = "se-contents"  # 본문만(아래 댓글 reply_text는 빼야 한다)

_BLOCK_TAGS = {"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "td", "th", "table", "ul", "ol"}
_VOID_TAGS = {"br", "img", "hr", "input", "meta", "link", "source", "wbr"}


class _ClassText(HTMLParser):
    """class에 target이 들어 있는 첫 요소 안의 글만 모은다(script·style 제외)."""

    def __init__(self, target: str) -> None:
        super().__init__(convert_charrefs=True)
        self.target, self.depth, self.skip, self.done, self.out = target, 0, 0, False, []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if self.done:
            return
        if self.depth:
            if tag in ("script", "style"):
                self.skip += 1
            if tag not in _VOID_TAGS:
                self.depth += 1
            if tag in _BLOCK_TAGS:
                self.out.append("\n")
        elif self.target in (dict(attrs).get("class") or "").split():
            self.depth = 1

    def handle_endtag(self, tag: str) -> None:
        if self.depth and tag not in _VOID_TAGS:
            self.depth -= 1
            if tag in ("script", "style"):
                self.skip -= 1
            if tag in _BLOCK_TAGS:
                self.out.append("\n")
            if self.depth == 0:
                self.done = True

    def handle_data(self, data: str) -> None:
        if self.depth and not self.skip:
            self.out.append(data)


def html_to_text(html: str, css_class: str) -> str:
    """페이지에서 css_class 요소의 본문 글만. 공백을 줄이고 빈 줄은 문단 경계 하나로."""
    p = _ClassText(css_class)
    p.feed(html)
    text = "".join(p.out)
    text = re.sub(r"[ \t\xa0​]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{2,}", "\n\n", text).strip()


def graph_terms(graph: Mapping[str, Any]) -> list[str]:
    """공통 그래프 노드 라벨·별칭(청크 고르기용)."""
    out: list[str] = []
    for n in graph.get("nodes", []):
        out += [n.get("label") or ""] + list(n.get("aliases") or [])
    return [t for t in out if t]


def pick_chunk(chunks: list[str], terms: Iterable[str]) -> int:
    """서로 다른 용어가 가장 많이 나오는 청크 번호(같으면 앞). 용어는 공백을 빼고 찾는다.

    같은 용어가 되풀이되는 보상표 청크보다 여러 시스템을 설명하는 청크를 고르려고 종류 수로 센다."""
    keys = [t.replace(" ", "") for t in terms if t.strip()]
    best, best_n = 0, -1
    for i, c in enumerate(chunks):
        flat = c.replace(" ", "")
        n = sum(1 for k in set(keys) if k in flat)
        if n > best_n:
            best, best_n = i, n
    return best


def build_fixture(path: Path = FIXTURE, guide_ids: Iterable[int] = GUIDE_IDS,
                  patch_ids: Iterable[int] = PATCH_IDS, note: str = "") -> dict:
    import httpx

    from app.config import Settings
    from app.extract_worker import chunk_text

    graph = Settings.from_env().common_graph()
    terms = graph_terms(graph)
    chunks = []
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        for kind, ids, url_t, cls in (("guide", tuple(guide_ids), GUIDE_URL, GUIDE_CLASS),
                                      ("patch", tuple(patch_ids), PATCH_URL, PATCH_CLASS)):
            for i in ids:
                url = url_t.format(i)
                res = client.get(url)
                res.raise_for_status()
                parts = chunk_text(html_to_text(res.text, cls))
                if not parts:
                    raise RuntimeError(f"본문을 못 찾았어요: {url}")
                idx = 0 if kind == "guide" else pick_chunk(parts, terms)
                chunks.append({"id": f"{kind}-{i}-{idx}", "kind": kind, "url": url, "chunkIndex": idx,
                               "text": parts[idx]})
    data = {
        "note": note or ("T-413 A/B용 공식 출처 발췌(D-5). 가이드는 첫 청크, 패치 노트는 공통 그래프 라벨·별칭이 가장 여러 종류 "
                         "나오는 청크. 청크는 운영 chunk_text(1200자). 전문은 저장하지 않는다."),
        "fetchedAt": date.today().isoformat(),
        "chunks": chunks,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


# ── 지표(순수 함수) ───────────────────────────────────


def example_entity_names(prompt: str = DEFAULT_PROMPT) -> set[str]:
    """추출 프롬프트 예시에 나오는 게임 개념 엔티티 이름(추상구조 제외, 정규화)."""
    names: set[str] = set()
    for ex in _examples(prompt):
        body = json.loads(ex.split("출력:\n", 1)[1])
        for e in body["entities"]:
            if _norm_type(e["type"]) != _norm_type(TAG_ENTITY_TYPE):
                names.add(_norm_name(e["name"]))
    return names


def _flat(s: Any) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def graph_tag_pairs(graph: Mapping[str, Any]) -> dict[str, set[str]]:
    """공통 그래프의 알려진 노드→태그 짝: 라벨·별칭(공백 뺀 정규화 이름) → 그 노드 tags의 태그 라벨(공백 뺀 정규화).

    같은 이름이 여러 노드에 있으면(별칭 겹침) 태그를 합친다. 그래프 일치(참고 지표)에 쓴다."""
    label = {t["id"]: _flat(_norm_name(t["label"])) for t in graph.get("tags", []) if t.get("id") and t.get("label")}
    out: dict[str, set[str]] = {}
    for n in graph.get("nodes", []):
        tags = {label[t] for t in n.get("tags") or [] if t in label}
        for name in [n.get("label")] + list(n.get("aliases") or []):
            key = _flat(_norm_name(name))
            if key:
                out.setdefault(key, set()).update(tags)
    return out


def _rule_key(name: Any) -> str:
    return _flat(_norm_name(name)).lower()


def _rule_words(name: Any) -> tuple[str, ...]:
    """이름을 낱말로 나눈다(소문자, 공백·가운뎃점·쉼표·괄호·따옴표·줄표 등에서 끊음). 낱말 단위 포함 판정용(T-246)."""
    return tuple(w for w in NAME_WORD_SPLIT.split(_norm_name(name).lower()) if w)


def _contains_words(outer: tuple[str, ...], inner: tuple[str, ...]) -> bool:
    """outer 낱말 열 안에 inner 낱말 열이 이어서 그대로 있는지(낱말 경계를 지킴, 부분 문자열은 아님)."""
    k = len(inner)
    return 0 < k <= len(outer) and any(outer[i:i + k] == inner for i in range(len(outer) - k + 1))


def rule_matches(name: str, entry: Mapping[str, Any], mode: str | None = None) -> bool:
    """추출 개념 이름이 손 표시 시스템(entry: system, names = 정규화한 이름·별칭)과 같은 시스템인지.

    strict(T-246, 기본): 공백을 지우고 소문자로 바꿔 표시 이름이나 등록된 별칭 중 하나와 같거나, 추출 이름의 낱말 열 안에
    표시 이름(별칭 아님)의 낱말 열이 이어서 그대로 들어 있을 때만 같다. 추출 이름이 더 짧은 쪽("레벨" ↔ "레벨 차이 보정")과
    별칭 포함("주간 보스" ↔ 별칭 "보스")은 맞지 않는다. 낱말 경계를 지키므로 "메소마켓"은 "메소"를 포함하지 않는다.
    loose(T-242, 표시 파일 matching): 공백을 지우고 소문자로 같거나 한쪽이 다른 쪽을 포함하면 같다."""
    mode = mode or entry.get("match") or DEFAULT_NAME_MATCH
    n = _rule_key(name)
    if not n:
        return False
    if mode == "loose":
        return any(n == c or c in n or n in c for c in entry["names"])
    return n in entry["names"] or _contains_words(_rule_words(name), _rule_words(entry["system"]))


def load_rule_systems(path: Path = RULE_SYSTEMS, graph: Mapping[str, Any] | None = None,
                      name_match: str = DEFAULT_NAME_MATCH) -> dict[str, list[dict[str, Any]]]:
    """손 표시 파일 → {청크: [{system, names(정규화 이름·별칭), tags(정규화 태그 라벨)}]}. 고정본·홀드아웃을 합친다
    (청크 id가 겹치지 않는다). graph를 주면 태그 id를 라벨로 바꾸고, 없으면 id 그대로 둔다. 파일이 없으면 빈 dict.
    name_match(strict·loose, T-246)는 항목의 match에 담아 rule_matches가 쓴다."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    label = {t["id"]: t["label"] for t in (graph or {}).get("tags", []) if t.get("id")}
    out: dict[str, list[dict[str, Any]]] = {}
    for x in [*data.get("fixture", []), *data.get("holdout", [])]:
        names = {_rule_key(n) for n in [x["system"], *x.get("aliases", [])]} - {""}
        tags = {_flat(_norm_name(label.get(t, t))) for t in x["tags"]}
        out.setdefault(x["chunkId"], []).append({"system": x["system"], "names": names, "tags": tags,
                                                 "match": name_match})
    return out


def rule_metrics(pairs: Iterable[tuple[str, str]], judged: Mapping[tuple[str, str], bool | None],
                 rules: list[Mapping[str, Any]], game_names: Iterable[str] = ()) -> dict[str, Any]:
    """손 표시 시스템(rules) 기준 지표(T-242). pairs는 (게임 개념, 태그) 연결, judged는 그 연결의 손 판정.
    ruleSystems: 표시 시스템 수. ruleMatched: 이름이 맞는 추출 개념이 하나라도 있는 것(연결과 상관없이).
    ruleCorrect: 이름이 맞는 개념에 손 판정 맞음 연결이 하나라도 있는 것(관문 rule 분모의 분자).
    rulePairs·rulePairHits: 표시한 (시스템, 태그) 짝 수와, 이름이 맞는 개념이 그 태그로 이어진 짝 수(반대 방향 재현율)."""
    pairs = list(pairs)
    names = list(game_names)
    out = {"ruleSystems": len(rules), "ruleMatched": 0, "ruleCorrect": 0, "rulePairs": 0, "rulePairHits": 0,
           "ruleHits": []}
    for e in rules:
        mine = [(g, t) for g, t in pairs if rule_matches(g, e)]
        out["ruleMatched"] += any(rule_matches(g, e) for g in names) or bool(mine)
        out["ruleCorrect"] += any(judged.get(p) is True for p in mine)
        hit = {_flat(t) for _, t in mine} & e["tags"]
        out["rulePairs"] += len(e["tags"])
        out["rulePairHits"] += len(hit)
        if hit:
            out["ruleHits"].append([e["system"], sorted(hit)])
    return out


def chunk_metrics(text: str, entities: list[Mapping[str, Any]], relationships: list[Mapping[str, Any]],
                  vocabulary: Iterable[str], seed_labels: Iterable[str] = (),
                  example_names: Iterable[str] = (),
                  known_pairs: Mapping[str, set[str]] | None = None,
                  labels: Mapping[tuple[str, str, str], bool] | None = None, chunk: str = "",
                  rules: list[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """청크 하나의 추출 결과(파싱 직후 원본) → 지표. 운영과 같이 filter_extraction 뒤 수를 센다.

    known_pairs(graph_tag_pairs)를 주면 그래프 일치(graphPairs·graphAgree)도 센다.
    labels(load_tag_labels)와 chunk id를 주면 게임 개념 → 태그 연결마다 손 판정과 대조한다(T-236 관문):
    pairOk·pairBad·pairUnjudged, 맞는 연결이 있는 게임시스템 수 correctSystems. pairs는 연결 목록(보고·판정 추가용).
    rules(load_rule_systems의 그 청크 몫, T-242)를 주면 손 표시 시스템 기준 지표(rule_metrics)도 더한다."""
    vocab = {_norm_name(v) for v in vocabulary}
    allowed_types = {_norm_type(t) for t in ENTITY_TYPES}
    abstract = _norm_type(TAG_ENTITY_TYPE)
    seeds = {_norm_name(s) for s in seed_labels}
    examples = {_norm_name(x) for x in example_names}
    flat_text = _flat(text)

    raw_types = [_norm_type(e.get("type", e.get("entity_type"))) for e in entities]
    kept_e, kept_r = filter_extraction(entities, relationships, vocabulary)

    game: dict[str, str] = {}  # 정규화 이름 → 원래 이름(게임 개념만, 청크 안 중복 하나로)
    systems: set[str] = set()  # 게임시스템 유형으로 한 번이라도 선언된 이름
    tags: set[str] = set()
    for e in kept_e:
        name = _norm_name(e.get("name", e.get("entity_name")))
        t = _norm_type(e.get("type", e.get("entity_type")))
        if not name:
            continue
        if t == abstract:
            tags.add(name)
        elif t in allowed_types:
            game.setdefault(name, str(e.get("name", e.get("entity_name"))))
            if t == _norm_type(SYSTEM_TYPE):
                systems.add(name)
    linked: set[str] = set()
    pairs: set[tuple[str, str]] = set()  # (게임 개념, 태그) 연결, 방향 무시·중복 하나로
    for r in kept_r:
        a = _norm_name(r.get("source", r.get("src_id")))
        b = _norm_name(r.get("target", r.get("tgt_id")))
        # 관계 끝이 통제 어휘 라벨이면 엔티티로 선언하지 않았어도 연결로 본다(LightRAG는 끝 이름으로 엔티티를 만든다)
        if a in game and (b in tags or b in vocab):
            linked.add(a)
            pairs.add((a, b))
        if b in game and (a in tags or a in vocab):
            linked.add(b)
            pairs.add((b, a))
    judged = {(g, t): (labels or {}).get((chunk, _flat(g), _flat(t))) for g, t in pairs}
    correct = {g for (g, t), v in judged.items() if v is True}
    graph_pairs = graph_agree = 0
    for g, t in pairs:
        known = (known_pairs or {}).get(_flat(g))
        if known is not None:
            graph_pairs += 1
            graph_agree += _flat(t) in known

    copied = sorted(n for n in game if n in examples and _flat(n) not in flat_text)
    ungrounded = sorted(n for n in game if _flat(n) not in flat_text)
    return {
        "entities": len(kept_e),
        "relationships": len(kept_r),
        "rawEntities": len(entities),
        "rawRelationships": len(relationships),
        "typeOther": sum(t == "other" for t in raw_types),
        "typeOutside": sum(t not in allowed_types for t in raw_types),  # Other 포함
        "dropped": len(entities) - len(kept_e),  # 목록 밖 추상구조 + 목록 밖 유형
        "gameEntities": len(game),
        "linkedGame": len(linked),
        "gameSystems": len(systems),
        "linkedSystems": len(linked & systems),
        "graphPairs": graph_pairs,
        "graphAgree": graph_agree,
        "pairs": sorted([g, t] for g, t in pairs),
        "pairOk": sum(v is True for v in judged.values()),
        "pairBad": sum(v is False for v in judged.values()),
        "pairUnjudged": sum(v is None for v in judged.values()),
        "correctSystems": len(correct & systems),
        "tags": len(tags),
        "copiedExamples": copied,
        "ungroundedGame": len(ungrounded),
        "seedNameHits": sorted(n for n in game if n in seeds),
        **(rule_metrics(pairs, judged, rules, game) if rules is not None else {}),
    }


def summarize(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    """한 조합(모델 × thinking)의 청크별 결과 → 요약. 파싱 실패 청크는 엔티티·연결 집계에서 뺀다."""
    n = len(rows)
    ok = [r for r in rows if r.get("metrics")]
    fails = n - len(ok)
    m = [r["metrics"] for r in ok]

    def total(k: str) -> int:
        return sum(x[k] for x in m)

    def per(k: str) -> float:
        return total(k) / len(m) if m else 0.0

    game, linked = total("gameEntities"), total("linkedGame")
    systems, linked_sys = sum(x.get("gameSystems", 0) for x in m), sum(x.get("linkedSystems", 0) for x in m)
    gp, ga = sum(x.get("graphPairs", 0) for x in m), sum(x.get("graphAgree", 0) for x in m)
    with_link = sum(1 for x in m if x["linkedGame"] > 0)
    p_ok, p_bad, p_un = (sum(x.get(k, 0) for x in m) for k in ("pairOk", "pairBad", "pairUnjudged"))
    correct_sys = sum(x.get("correctSystems", 0) for x in m)
    with_correct = sum(1 for x in m if x.get("correctSystems", 0) > 0 or x.get("pairOk", 0) > 0)
    secs = [r["seconds"] for r in rows if r.get("seconds") is not None]
    rule_sys, rule_ok = sum(x.get("ruleSystems", 0) for x in m), sum(x.get("ruleCorrect", 0) for x in m)
    rule_chunks = [x for x in m if x.get("ruleSystems", 0)]
    rule_pairs = sum(x.get("rulePairs", 0) for x in m)
    return {
        "chunks": n,
        "parseFail": fails,
        "parseFailRate": fails / n if n else 0.0,
        "entitiesPerChunk": per("entities"),
        "relationshipsPerChunk": per("relationships"),
        "linkRate": linked / game if game else 0.0,
        "gameEntities": game,
        "linkedGame": linked,
        "chunksWithLink": with_link,
        "chunkLinkRate": with_link / len(m) if m else 0.0,
        "systemLinkRate": linked_sys / systems if systems else 0.0,
        "gameSystems": systems,
        "linkedSystems": linked_sys,
        "graphPairs": gp,
        "graphAgree": ga,
        "graphAgreeRate": ga / gp if gp else 0.0,
        "pairOk": p_ok,
        "pairBad": p_bad,
        "pairUnjudged": p_un,
        "precision": p_ok / (p_ok + p_bad) if p_ok + p_bad else 0.0,
        "correctSystems": correct_sys,
        "correctLinkRate": correct_sys / systems if systems else 0.0,
        "chunksWithCorrectLink": with_correct,
        "correctChunkRate": with_correct / len(m) if m else 0.0,
        # 손 표시 분모(T-242): 규칙을 말하는 게임시스템 중 맞는 연결이 있는 것, 표시 시스템이 있는 청크 중 맞는 연결이 있는 것
        "ruleSystems": rule_sys,
        "ruleMatched": sum(x.get("ruleMatched", 0) for x in m),
        "ruleCorrect": rule_ok,
        "ruleLinkRate": rule_ok / rule_sys if rule_sys else 0.0,
        "ruleChunks": len(rule_chunks),
        "ruleChunksWithCorrect": sum(1 for x in rule_chunks if x.get("ruleCorrect", 0) > 0),
        "ruleChunkRate": (sum(1 for x in rule_chunks if x.get("ruleCorrect", 0) > 0) / len(rule_chunks)
                          if rule_chunks else 0.0),
        "rulePairs": rule_pairs,
        "rulePairHits": sum(x.get("rulePairHits", 0) for x in m),
        "jsonModeChunks": sum(1 for r in rows if r.get("jsonMode")),
        "typeOtherRate": total("typeOther") / total("rawEntities") if m and total("rawEntities") else 0.0,
        "typeOutsideRate": total("typeOutside") / total("rawEntities") if m and total("rawEntities") else 0.0,
        "dropped": total("dropped"),
        "copiedExamples": sum(len(x["copiedExamples"]) for x in m),
        "ungroundedGameRate": total("ungroundedGame") / game if game else 0.0,
        "secondsPerChunk": sum(secs) / len(secs) if secs else 0.0,
        "secondsMax": max(secs) if secs else 0.0,
        "promptTokens": max((r.get("promptTokens") or 0) for r in rows) if rows else 0,
        "outputTokensPerChunk": (sum(r.get("outputTokens") or 0 for r in ok) / len(ok)) if ok else 0.0,
    }


def passes(s: Mapping[str, Any], denominator: str = "system") -> bool:
    """L1 관문(T-236 정의, 메인 판정 2026-12-09 "틀린 태그 연결은 없는 연결보다 나쁨"): 파싱 실패 ≤ 5%,
    손 판정 정밀도 ≥ 80%(미판정 연결 0), 맞는 연결률(맞는 연결이 있는 게임시스템) ≥ 70%, 맞는 연결 청크 ≥ 80%.
    게임시스템 연결률(틀린 연결 포함, T-209 관문)은 참고 지표로 내렸다.
    denominator가 rule(T-242)이면 맞는 연결률·청크의 분모를 손 표시(규칙을 말하는 게임시스템, 그런 시스템이 있는 청크)로 바꾼다.
    문턱(70%·80%)과 정밀도·파싱 조건은 같다."""
    return not gate_misses(s, denominator)


def gate_misses(s: Mapping[str, Any], denominator: str = "system") -> list[str]:
    """미달 항목 이름(표·보고용). 통과면 빈 목록."""
    if denominator not in GATE_DENOMINATORS:
        raise ValueError(f"관문 분모는 {','.join(GATE_DENOMINATORS)} 중 하나예요: {denominator}")
    rule = denominator == "rule"
    out = []
    if s["parseFailRate"] > MAX_PARSE_FAIL:
        out.append("파싱")
    if s.get("pairUnjudged", 0) or not (s.get("pairOk", 0) + s.get("pairBad", 0)):
        out.append("미판정")
    elif s["precision"] < MIN_PRECISION:
        out.append("정밀도")
    if s.get("ruleLinkRate" if rule else "correctLinkRate", 0.0) < MIN_LINK_RATE:
        out.append("맞는 연결")
    if s.get("ruleChunkRate" if rule else "correctChunkRate", 0.0) < MIN_CHUNK_LINK_RATE:
        out.append("청크")
    return out


def choose_default(summaries: Mapping[str, Mapping[str, Any]], denominator: str = "system") -> str | None:
    """관문을 넘는 조합 중 맞는 연결률 높은 순, 같으면 빠른 순. 없으면 None(지금 기본값 유지)."""
    ok = [(k, s) for k, s in summaries.items() if passes(s, denominator)]
    if not ok:
        return None
    rate = "ruleLinkRate" if denominator == "rule" else "correctLinkRate"
    return sorted(ok, key=lambda kv: (-kv[1][rate], kv[1]["secondsPerChunk"]))[0][0]


def pending_chunks(chunks: list[Mapping[str, Any]], rows: Iterable[Mapping[str, Any]], key: str) -> list[Mapping[str, Any]]:
    """이어 돌리기: 이 조합(key)으로 이미 결과 줄이 있는 청크는 빼고 남은 청크만(고정본 순서)."""
    done = {r["chunk"] for r in rows if r.get("combo") == key}
    return [c for c in chunks if c["id"] not in done]


def hopeless(fails: int, limit: int, max_fail: float = MAX_PARSE_FAIL) -> bool:
    """실패가 허용 수(limit × max_fail, 내림)를 넘어 남은 청크가 모두 성공해도 관문을 못 넘는지."""
    return fails > int(limit * max_fail + 1e-9)


def deadline_from(start: datetime, hhmm: str) -> datetime:
    """start 다음에 처음 오는 HH:MM(자정을 넘으면 다음 날). 밤 시간창 끝 전에 멈추려고 쓴다(T-209)."""
    h, m = (int(x) for x in hhmm.split(":"))
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"--until 형식은 HH:MM이에요: {hhmm!r}")
    d = start.replace(hour=h, minute=m, second=0, microsecond=0)
    return d if d > start else d + timedelta(days=1)


def should_abort(err: BaseException) -> bool:
    """청크 탓이 아닌 오류인지: 맥 Ollama가 꺼졌거나(시간창 끝 등) 연결이 끊김, 또는 4xx(모델을 안 받음 등 설정 오류).
    이런 청크는 결과 줄을 남기지 않고 실행을 멈춘다(남기면 파싱 실패로 세고 이어 돌리기에서 건너뛴다).

    응답 시간 초과(ReadTimeout)는 모델이 느린 것이라 그 청크 실패로 센다(T-413과 같음)."""
    import httpx

    from app.extract_worker import ExtractConfigError

    if isinstance(err, ExtractConfigError):
        return True
    cause = err.__cause__ or err
    return isinstance(cause, (httpx.ConnectError, httpx.RemoteProtocolError, ConnectionError))


def combo_key(model: str, think: bool, prompt: str = DEFAULT_PROMPT, steps: str = "one",
              tag_prompt: str = "v1", step1_tags: str = "keep", verify_prompt: str = "v1",
              types: str = "system", retype: bool = False, glean: bool = False, lines: bool = False) -> str:
    """조합 키. v1(기본) 프롬프트·한 단계는 T-413·T-185 결과 줄과 같은 키를 쓰려고 접미사를 붙이지 않는다.
    2단계 프롬프트가 v1이 아니면(T-236, 운영 기본 v2여도) " tag=v2"가 붙는다(한 단계에는 2단계 프롬프트가 없어 붙이지 않음)."""
    key = f"{model} think={'on' if think else 'off'}"
    if prompt != DEFAULT_PROMPT:
        key += f" prompt={prompt}"
    if steps == "one":
        return key
    key += f" steps={steps}"
    if tag_prompt != "v1":  # T-233 줄 키를 그대로 두려고 v1 기준
        key += f" tag={tag_prompt}"
    if types != "system":  # T-240, 게임시스템만(T-238까지)은 접미사 없음
        key += f" types={types}"
    if retype:  # T-245, 목록 밖 추상구조를 게임시스템으로 바꿔 묻기(끔은 접미사 없음)
        key += " retype=on"
    if glean:  # T-246, 놓친 게임시스템 다시 묻기(끔은 접미사 없음)
        key += " glean=on"
    if lines:  # T-246, 2단계에 개념이 나온 줄 단서(끔은 접미사 없음)
        key += " lines=on"
    if step1_tags == "keep":  # T-238, keep(T-236까지)은 접미사 없음
        return key
    key += f" s1={step1_tags}"
    # 확인 프롬프트 판본은 확인 호출이 있을 때만, v1이 아니면 붙인다(운영 기본 v2여도, 처음 실측 줄 키를 그대로 두려고)
    return key if verify_prompt == "v1" or step1_tags == "drop" else f"{key} vp={verify_prompt}"


def with_glean(row: Mapping[str, Any], ents: list, text: str, vocabulary: Iterable[str]) -> list:
    """줄에 놓친 게임시스템 응답(glean, T-246)이 있으면 그 개념을 더한 엔티티 목록. 응답이 JSON이 아니면 그대로."""
    g = row.get("glean")
    if not g or g.get("error"):
        return ents
    try:
        items = parse_glean(g.get("content") or "")
    except ValueError:
        return ents
    return [*ents, *glean_entities(items, text, ents, vocabulary)]


def apply_steps(row: Mapping[str, Any], text: str, vocabulary: Iterable[str], graph: Mapping[str, Any],
                threshold: float = TAG_LINK_THRESHOLD, subject_mode: str = DEFAULT_SUBJECT_MATCH,
                agree: bool = False) -> tuple[list[dict], list[dict], dict[str, Any]]:
    """결과 줄 → 지표에 넘길 (엔티티, 관계)와 2단계 정보. 한 단계 줄은 원본 그대로(정보는 빈 dict).

    2단계 줄: 1단계 원본에서 예시 베낌을 거르고(filter_example_copies), 2단계 응답마다 parse_tag_links →
    select_tag_links(threshold, 근거 구절 확인, 줄의 tagPrompt가 v2면 subject 확인) → tag_link_additions를 더한다.
    응답이 JSON이 아니거나 호출이 실패한 개념은 연결 없이 넘어간다. info["links"]는 더한 (개념, 태그) 목록(손 판정 대조).

    subject_mode(T-240)는 2단계 답·확인 답의 subject 맞추기(subject_matches). agree(T-240)면 verify-all에서 1단계 관계와
    2단계 연결이 같은 짝(두 호출이 따로 같은 연결을 냄)은 확인을 통과하지 못해도 남긴다."""
    ents, rels = list(row["entitiesRaw"]), list(row["relationshipsRaw"])
    if row.get("steps") != "two":
        return ents, rels, {}
    if row.get("retype"):  # T-245: 글에 있는 목록 밖 추상구조 이름은 게임시스템으로(2단계가 물은 것과 같게)
        ents = retype_unknown_abstract(ents, vocabulary, text)
    ents, rels, dropped = filter_example_copies(text, ents, rels, row.get("prompt") or DEFAULT_PROMPT)
    ents = with_glean(row, ents, text, vocabulary)  # T-246: 1단계가 놓친 게임시스템(2단계가 물은 것과 같게)
    v2 = (row.get("tagPrompt") or "v1") != "v1"  # subject 확인(v2·v3). tagPrompt가 없는 줄은 T-233(v1)
    info = {"exampleDropped": dropped, "calls": 0, "callFails": 0, "linkedByStep2": 0, "added": 0, "links": [],
            "why": {"outside": 0, "low": 0, "evidence": 0, "subject": 0, "dup": 0, "over": 0}}
    mode = row.get("step1Tags") or "keep"  # T-238. 없는 줄은 1단계 관계 그대로
    checked: set[tuple[str, str]] = set()  # verify-all: 확인을 통과한 2단계 연결
    if mode == "verify-all":
        checked = set(verified_pairs(row, text, vocabulary, graph, threshold, "step2Verify", subject_mode)) | set(
            verified_pairs(row, text, vocabulary, graph, threshold, subject_mode=subject_mode))
    agreed: set[tuple[str, str]] = set()
    if agree and mode == "verify-all":
        agreed = set(step1_tag_relations(ents, rels, vocabulary)) & set(
            step2_pairs(row, text, vocabulary, graph, threshold, subject_mode))
        checked |= agreed
    if mode != "keep":
        kept = verified_pairs(row, text, vocabulary, graph, threshold, subject_mode=subject_mode) \
            if mode in ("verify", "verify-all") else []
        kept = list(dict.fromkeys([*kept, *sorted(agreed)]))
        info["step1Pairs"] = len(step1_tag_relations(ents, rels, vocabulary))
        info["step1Kept"] = len(kept)
        rels = drop_step1_tag_relations(rels, vocabulary, kept)
    for call in row.get("step2") or []:
        info["calls"] += 1
        if call.get("error"):
            info["callFails"] += 1
            continue
        try:
            items = parse_tag_links(call.get("content") or "")
        except ValueError:
            info["callFails"] += 1
            continue
        names = concept_names(call["entity"], graph) if v2 else None
        picked, why = select_tag_links(items, text, vocabulary, threshold, subject_names=names, subject_mode=subject_mode)
        for k, v in why.items():
            info["why"][k] += v
        if mode == "verify-all":
            n = len(picked)
            picked = [p for p in picked if (_norm_name(call["entity"]), p["label"]) in checked]
            info["why"]["verify"] = info["why"].get("verify", 0) + n - len(picked)
        e2, r2 = tag_link_additions(call["entity"], picked, graph)
        ents += e2
        rels += r2
        info["added"] += len(r2)
        info["linkedByStep2"] += bool(r2)
        info["links"] += [[call["entity"], p["label"]] for p in picked]
    return ents, rels, info


def step2_pairs(row: Mapping[str, Any], text: str, vocabulary: Iterable[str], graph: Mapping[str, Any],
                threshold: float = TAG_LINK_THRESHOLD, subject_mode: str = DEFAULT_SUBJECT_MATCH) -> list[tuple[str, str]]:
    """줄의 2단계 응답에서 select_tag_links가 고른 짝(개념 정규화 이름, 라벨). 확인과 상관없이(agree 계산용, T-240)."""
    v2 = (row.get("tagPrompt") or "v1") != "v1"
    out = []
    for call in row.get("step2") or []:
        if call.get("error"):
            continue
        try:
            items = parse_tag_links(call.get("content") or "")
        except ValueError:
            continue
        names = concept_names(call["entity"], graph) if v2 else None
        picked, _ = select_tag_links(items, text, vocabulary, threshold, subject_names=names, subject_mode=subject_mode)
        out += [(_norm_name(call["entity"]), p["label"]) for p in picked]
    return list(dict.fromkeys(out))


def verified_pairs(row: Mapping[str, Any], text: str, vocabulary: Iterable[str], graph: Mapping[str, Any],
                   threshold: float = TAG_LINK_THRESHOLD, field: str = "step1Verify",
                   subject_mode: str = DEFAULT_SUBJECT_MATCH) -> list[tuple[str, str]]:
    """줄의 확인 응답(field: step1Verify = 1단계 태그 관계, step2Verify = verify-all의 2단계 연결)에서 tag_verified를
    통과한 짝(개념 정규화 이름, 라벨). 응답이 없거나 JSON이 아니거나 호출이 실패한 짝은 남기지 않는다(T-238)."""
    out = []
    for call in row.get(field) or []:
        if call.get("error"):
            continue
        try:
            ans = parse_tag_verify(call.get("content") or "")
        except ValueError:
            continue
        if tag_verified(ans, text, concept_names(call["entity"], graph), threshold, subject_mode) is None:
            out.append((_norm_name(call["entity"]), call["label"]))
    return out


def format_table(summaries: Mapping[str, Mapping[str, Any]], memory: Mapping[str, Mapping[str, Any]] | None = None,
                 denominator: str = "system") -> str:
    """denominator(T-242)는 관문 칸이 쓰는 분모. 두 분모의 맞는 연결률은 늘 같이 보인다."""
    memory = memory or {}
    rule = denominator == "rule"
    head = ("| 조합 | 파싱 실패 | 엔티티/청크 | 관계/청크 | 손 판정 정밀도(관문, 미판정) | "
            f"맞는 연결률(뽑은 게임시스템{', 관문' if not rule else ''}) | 맞는 연결 청크{'(관문)' if not rule else ''} | "
            f"맞는 연결률(규칙 시스템 손 표시{', 관문' if rule else ''}) | 규칙 청크{'(관문)' if rule else ''} | "
            "표시 짝 재현 | 게임시스템 연결률(참고) | 연결 청크(참고) | 전체 연결률(참고) | "
            "그래프 일치(참고) | 초/청크(최대) | 최대 메모리 | Other·목록 밖 유형 | 예시 베낌 | JSON 모드 | 관문 |")
    lines = [head, "| " + " | ".join(["---"] * 20) + " |"]
    for k, s in summaries.items():
        mem = memory.get(k) or {}
        gb = lambda b: f"{b / 1e9:.1f}GB" if b else "—"  # noqa: E731
        lines.append(
            f"| {k} | {s['parseFail']}/{s['chunks']} ({s['parseFailRate']:.0%}) | {s['entitiesPerChunk']:.1f} | "
            f"{s['relationshipsPerChunk']:.1f} | "
            f"{s.get('pairOk', 0)}/{s.get('pairOk', 0) + s.get('pairBad', 0)} ({s.get('precision', 0.0):.0%})"
            f"{' 미판정 ' + str(s['pairUnjudged']) if s.get('pairUnjudged') else ''} | "
            f"{s.get('correctSystems', 0)}/{s['gameSystems']} ({s.get('correctLinkRate', 0.0):.0%}) | "
            f"{s.get('chunksWithCorrectLink', 0)}/{s['chunks'] - s['parseFail']} ({s.get('correctChunkRate', 0.0):.0%}) | "
            f"{s.get('ruleCorrect', 0)}/{s.get('ruleSystems', 0)} ({s.get('ruleLinkRate', 0.0):.0%}) | "
            f"{s.get('ruleChunksWithCorrect', 0)}/{s.get('ruleChunks', 0)} ({s.get('ruleChunkRate', 0.0):.0%}) | "
            f"{s.get('rulePairHits', 0)}/{s.get('rulePairs', 0)} | "
            f"{s['linkedSystems']}/{s['gameSystems']} ({s['systemLinkRate']:.0%}) | "
            f"{s['chunksWithLink']}/{s['chunks'] - s['parseFail']} ({s['chunkLinkRate']:.0%}) | "
            f"{s['linkedGame']}/{s['gameEntities']} ({s['linkRate']:.0%}) | "
            f"{s['graphAgree']}/{s['graphPairs']} | {s['secondsPerChunk']:.1f} ({s['secondsMax']:.0f}) | "
            f"ps {gb(mem.get('psSize'))} · RSS {gb(mem.get('rss'))} | "
            f"{s['typeOtherRate']:.0%} · {s['typeOutsideRate']:.0%} | {s['copiedExamples']} | "
            f"{s['jsonModeChunks']}/{s['chunks']} | "
            f"{'통과' if passes(s, denominator) else '미달(' + '·'.join(gate_misses(s, denominator)) + ')'} |")
    return "\n".join(lines)


def load_tag_labels(path: Path = TAG_LABELS) -> dict[tuple[str, str, str], bool]:
    """손 판정 파일 → {(청크, 개념, 태그 라벨)(둘 다 공백 뺀 정규화): 맞음}. 파일이 없으면 빈 dict."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {(x["chunk"], _flat(_norm_name(x["entity"])), _flat(_norm_name(x["label"]))): bool(x["ok"])
            for x in data["labels"]}


def summarize_steps(rows: list[Mapping[str, Any]],
                    labels: Mapping[tuple[str, str, str], bool] | None = None) -> dict[str, Any]:
    """2단계 조합의 단계별 요약(report가 apply_steps로 채운 step2Info와 줄의 단계별 시간). 1단계 실패 청크는 뺀다.

    labels(load_tag_labels)를 주면 2단계로 더한 연결을 손 판정과 대조해 맞음·틀림·미판정 수를 센다(T-236)."""
    ok = [r for r in rows if r.get("metrics") and r.get("step2Info") is not None]
    infos = [r["step2Info"] for r in ok]
    calls = sum(i["calls"] for i in infos)
    secs2 = [c["seconds"] for r in ok for c in r.get("step2") or [] if c.get("seconds") is not None]
    why: dict[str, int] = {}
    for i in infos:
        for k, v in i["why"].items():
            why[k] = why.get(k, 0) + v
    judged = [(labels or {}).get((r["chunk"], _flat(_norm_name(e)), _flat(_norm_name(t)))) for r in ok
              for e, t in r["step2Info"].get("links") or []]
    return {
        "chunks": len(ok),
        "step1SecondsPerChunk": sum(r.get("step1Seconds") or 0 for r in ok) / len(ok) if ok else 0.0,
        "step2SecondsPerChunk": sum(r.get("step2Seconds") or 0 for r in ok) / len(ok) if ok else 0.0,
        "calls": calls,
        "callFails": sum(i["callFails"] for i in infos),
        "secondsPerCall": sum(secs2) / len(secs2) if secs2 else 0.0,
        "linkedByStep2": sum(i["linkedByStep2"] for i in infos),
        "added": sum(i["added"] for i in infos),
        "why": why,
        "exampleDropped": sum(len(i["exampleDropped"]) for i in infos),
        "judgedOk": sum(j is True for j in judged),
        "judgedBad": sum(j is False for j in judged),
        "unjudged": sum(j is None for j in judged),
    }


def format_step_table(steps: Mapping[str, Mapping[str, Any]], threshold: float = TAG_LINK_THRESHOLD) -> str:
    """2단계 조합만: 단계별 시간, 2단계 호출·실패, 연결이 생긴 개념 수, 버린 답 이유, 걸러낸 예시 베낌."""
    head = (f"| 조합(2단계, 문턱 {threshold:g}) | 1단계 초/청크 | 2단계 초/청크 | 2단계 호출(실패) | 초/호출 | "
            "2단계로 연결된 개념 | 더한 관계 | 손 판정 맞음/판정(미판정) | "
            "버린 답(목록 밖·낮은 확신·근거 없음·대상 다름·중복·초과·확인 탈락) | 걸러낸 예시 베낌 |")
    lines = [head, "| " + " | ".join(["---"] * 10) + " |"]
    for k, s in steps.items():
        w = s["why"]
        n = s.get("judgedOk", 0) + s.get("judgedBad", 0)
        judged = (f"{s['judgedOk']}/{n} ({s['judgedOk'] / n:.0%})" if n else "—") + (
            f" (미판정 {s['unjudged']})" if s.get("unjudged") else "")
        lines.append(
            f"| {k} | {s['step1SecondsPerChunk']:.1f} | {s['step2SecondsPerChunk']:.1f} | {s['calls']} ({s['callFails']}) | "
            f"{s['secondsPerCall']:.1f} | {s['linkedByStep2']} | {s['added']} | {judged} | "
            f"{w.get('outside', 0)}·{w.get('low', 0)}·{w.get('evidence', 0)}·{w.get('subject', 0)}·"
            f"{w.get('dup', 0)}·{w.get('over', 0)}·{w.get('verify', 0)} | "
            f"{s['exampleDropped']} |")
    return "\n".join(lines)


# ── 실행(네트워크: 맥 Ollama만) ─────────────────────────


class MemorySampler:
    """1초마다 /api/ps size 합과 ollama 프로세스 RSS 합의 최댓값을 잰다."""

    def __init__(self, base: str = OLLAMA, interval: float = 1.0) -> None:
        self.base, self.interval = base, interval
        self.ps_max = self.rss_max = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _sample(self) -> None:
        import httpx

        try:
            models = httpx.get(self.base + "/api/ps", timeout=2).json().get("models") or []
            self.ps_max = max(self.ps_max, sum(int(m.get("size") or 0) for m in models))
        except Exception:  # 재기만 하니 실패는 넘긴다
            pass
        try:
            out = subprocess.run(["ps", "-axo", "rss=,comm="], capture_output=True, text=True, timeout=2).stdout
            rss = sum(int(l.split(None, 1)[0]) * 1024 for l in out.splitlines()
                      if "ollama" in l.lower() and l.split(None, 1)[0].isdigit())
            self.rss_max = max(self.rss_max, rss)
        except Exception:
            pass

    def _run(self) -> None:
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(self.interval)

    def __enter__(self) -> "MemorySampler":
        self._t.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        self._t.join(timeout=5)
        self._sample()


def unload(model: str, base: str = OLLAMA) -> None:
    import httpx

    httpx.post(base + "/api/generate", json={"model": model, "keep_alive": 0}, timeout=60)


def run_one(chat: Any, text: str) -> dict[str, Any]:
    """청크 하나: 운영 함수(make_ollama_chat → parse_extraction)로 부르고 읽는다. 원본 응답과 시간·토큰을 남긴다."""
    import asyncio

    from app.extract_worker import ExtractParseError, parse_extraction

    t0 = time.monotonic()
    try:
        data = asyncio.run(chat(text))
    except Exception as e:  # 타임아웃·HTTP 오류·응답 모양 오류도 그 청크 실패로 센다
        out = {"seconds": time.monotonic() - t0, "error": f"{type(e).__name__}: {e}"[:300]}
        if should_abort(e):
            out["abort"] = True  # run_ab가 줄로 남기지 않고 멈춘다
        return out
    secs = time.monotonic() - t0
    msg = data.get("message") or {}
    json_mode = getattr(chat, "json_mode", None)
    out = {"seconds": secs, "jsonMode": bool(json_mode()) if json_mode else None,
           "promptTokens": data.get("prompt_eval_count"), "outputTokens": data.get("eval_count"),
           "loadSeconds": (data.get("load_duration") or 0) / 1e9, "thinkingChars": len(msg.get("thinking") or ""),
           "content": msg.get("content") or ""}
    try:
        out["entitiesRaw"], out["relationshipsRaw"] = parse_extraction(out["content"])
    except ExtractParseError as e:
        out["error"] = f"parse: {e}"
    return out


def run_two(chat: Any, tag_chat: Any, text: str, vocabulary: Iterable[str],
            prompt: str = DEFAULT_PROMPT, step1: Mapping[str, Any] | None = None,
            types: str = DEFAULT_TAG_LINK_TYPES, step2_cache: Mapping[str, Mapping[str, Any]] | None = None,
            retype: bool = False, glean_chat: Any = None, lines: bool = False) -> dict[str, Any]:
    """청크 하나를 두 단계로: run_one(1단계) → 예시 베낌을 거른 뒤 tag_link_targets의 개념마다 tag_chat(2단계).
    시간은 단계별로 남긴다. 베낀 개념은 어차피 버리므로 2단계로 묻지 않는다.

    1단계가 실패하면 2단계 없이 그 줄(청크 파싱 실패). 2단계 호출이 연결·설정 오류면 abort(줄을 남기지 않음),
    그 밖의 오류(시간 초과 등)는 그 개념의 error로만 남긴다.

    step1(같은 청크의 이전 2단계 줄)을 주면 1단계를 다시 부르지 않고 그 원본을 쓴다(--reuse-step1, T-236: 2단계
    프롬프트만 바꿔 같은 개념으로 비교하고, 밤 시간창을 아낀다). 줄에 step1Reused가 남는다.

    types(T-240)는 물을 개념 범위(tag_link_targets). step2_cache(개념 정규화 이름 → 같은 2단계 프롬프트의 이전 응답)에
    있는 개념은 다시 부르지 않고 그 응답을 쓴다(wide를 잴 때 게임시스템 응답은 이전 줄 그대로, 넓힌 개념만 새로)."""
    import asyncio

    if step1 is not None:
        r = {k: step1[k] for k in ("entitiesRaw", "relationshipsRaw", "content", "jsonMode", "promptTokens", "outputTokens")
             if k in step1}
        r.update(seconds=float(step1.get("step1Seconds") or 0.0), step1Reused=True)
    else:
        r = run_one(chat, text)
    r["step1Seconds"] = r["seconds"]
    r["step2Seconds"] = 0.0
    r["step2"] = []
    if r.get("error"):
        return r
    vocabulary = list(vocabulary)
    ents, rels, _ = filter_example_copies(text, r["entitiesRaw"], r["relationshipsRaw"], prompt)
    if retype:  # T-245: 줄에 표시해 표 계산·확인 호출이 같은 엔티티를 쓰게
        r["retype"] = True
        ents = retype_unknown_abstract(ents, vocabulary, text)
    if glean_chat is not None:  # T-246: 놓친 게임시스템을 한 번 더 묻고, 고른 것을 2단계로 묻는다
        t0 = time.monotonic()
        g: dict[str, Any] = {}
        try:
            data = asyncio.run(glean_chat(glean_user(text, [_get(e, "entity_name", "name") for e in ents])))
            g["content"] = (data.get("message") or {}).get("content") or ""
        except Exception as e:  # noqa: BLE001 — 다시 묻기 실패는 더하는 개념 없이 넘어간다
            g["error"] = f"{type(e).__name__}: {e}"[:300]
            if should_abort(e):
                return {"seconds": r["seconds"] + time.monotonic() - t0, "error": g["error"], "abort": True}
        g["seconds"] = time.monotonic() - t0
        r["glean"] = g
        r["step2Seconds"] += g["seconds"]
        ents = with_glean(r, ents, text, vocabulary)
    if lines:
        r["nameLines"] = True
    for ent in tag_link_targets(ents, rels, vocabulary, types, text):
        if step2_cache and ent["name"] in step2_cache:
            prev = dict(step2_cache[ent["name"]])
            prev["reused"] = True
            r["step2"].append(prev)
            r["step2Seconds"] += float(prev.get("seconds") or 0.0)
            continue
        t0 = time.monotonic()
        call: dict[str, Any] = {"entity": ent["name"]}
        try:
            data = asyncio.run(tag_chat(tag_link_user(text, ent, lines)))
            msg = data.get("message") or {}
            call.update(content=msg.get("content") or "", promptTokens=data.get("prompt_eval_count"),
                        outputTokens=data.get("eval_count"))
        except Exception as e:  # noqa: BLE001 — 그 개념 실패로 남긴다
            call["error"] = f"{type(e).__name__}: {e}"[:300]
            if should_abort(e):
                return {"seconds": r["seconds"] + time.monotonic() - t0, "error": call["error"], "abort": True}
        call["seconds"] = time.monotonic() - t0
        r["step2"].append(call)
        r["step2Seconds"] += call["seconds"]
    r["seconds"] = r["step1Seconds"] + r["step2Seconds"]
    return r


def run_verify(verify_chat: Any, text: str, base: Mapping[str, Any], vocabulary: Iterable[str],
               graph: Mapping[str, Any], prompt: str = DEFAULT_PROMPT, step2: bool = False,
               cache: Mapping[tuple[str, str], Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """1단계 태그 관계 확인(T-238): base(같은 청크의 2단계 결과, 1단계·2단계 원본)에서 예시 베낌을 거른 1단계 태그 관계
    짝마다 verify_chat을 부른다. 줄에는 base 원본에 step1Verify(짝마다 응답 원본·시간)를 더하고 시간은 확인 몫을 더한다.
    연결·설정 오류면 abort(줄을 남기지 않음), 그 밖의 오류는 그 짝의 error로만 남긴다(그 짝은 버림).

    step2(verify-all)면 2단계 v2가 고른 연결 중 1단계 확인에 없는 짝도 확인해 step2Verify에 남긴다. base에 이미
    step1Verify가 있으면(같은 청크의 verify 줄) 1단계 확인은 다시 부르지 않는다.
    cache((개념 정규화 이름, 라벨) → 같은 확인 프롬프트의 이전 응답, T-240)에 있는 짝은 다시 부르지 않는다."""
    import asyncio

    r = {k: v for k, v in base.items() if k not in ("combo", "metrics", "step2Info")}
    if r.get("error"):
        return r
    prev = float(r.get("verifySeconds") or 0.0)

    def ask(pairs: Iterable[tuple[str, str]], field: str) -> dict[str, Any] | None:
        for name, label in pairs:
            if cache and (name, label) in cache:
                prev = dict(cache[(name, label)])
                prev.update(entity=name, label=label, reused=True)
                r[field].append(prev)
                r["verifySeconds"] += float(prev.get("seconds") or 0.0)
                continue
            t0 = time.monotonic()
            call: dict[str, Any] = {"entity": name, "label": label}
            try:
                data = asyncio.run(verify_chat(tag_verify_user(text, name, label, graph)))
                call["content"] = (data.get("message") or {}).get("content") or ""
            except Exception as e:  # noqa: BLE001  그 짝 실패로 남긴다
                call["error"] = f"{type(e).__name__}: {e}"[:300]
                if should_abort(e):
                    return {"seconds": time.monotonic() - t0, "error": call["error"], "abort": True}
            call["seconds"] = time.monotonic() - t0
            r[field].append(call)
            r["verifySeconds"] += call["seconds"]
        return None

    r["verifySeconds"] = prev
    if "step1Verify" not in r:
        r["step1Verify"] = []
        ents, rels, _ = filter_example_copies(text, r["entitiesRaw"], r["relationshipsRaw"], prompt)
        if r.get("retype"):  # T-245: apply_steps와 같은 엔티티로
            ents = retype_unknown_abstract(ents, vocabulary, text)
        if (stop := ask(step1_tag_relations(ents, rels, vocabulary), "step1Verify")) is not None:
            return stop
    if step2:
        r["step2Verify"] = []
        done = {(_norm_name(c["entity"]), c["label"]) for c in r["step1Verify"]}
        _, _, info = apply_steps({**r, "step1Tags": "keep"}, text, vocabulary, graph)
        todo = list(dict.fromkeys((_norm_name(e), lab) for e, lab in info.get("links") or []))
        if (stop := ask([p for p in todo if p not in done], "step2Verify")) is not None:
            return stop
    r["seconds"] = float(r.get("seconds") or 0.0) + r["verifySeconds"] - prev
    return r


def _load_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def run_ab(models: Iterable[str], thinks: Iterable[bool], limit: int, out_dir: Path, base: str = OLLAMA,
           early_stop: bool = True, prompts: Iterable[str] = (DEFAULT_PROMPT,),
           deadline: datetime | None = None, steps: Iterable[str] = ("one",),
           tag_prompt: str = DEFAULT_TAG_PROMPT, reuse_step1: bool = False, step1_tags: str = "keep",
           fixture: Path = FIXTURE, verify_prompt: str = DEFAULT_TAG_VERIFY,
           types: str = DEFAULT_TAG_LINK_TYPES, retype: bool = False, glean: bool = False,
           lines: bool = False) -> None:
    """조합마다 청크를 차례로. early_stop이면 파싱 실패가 허용 수를 넘는 순간 그 조합을 멈춘다(관문 탈락 확정).
    느린 맥에서 청크마다 600초 타임아웃을 다 기다리지 않으려고 둔다(T-413).

    deadline이 지나면 새 청크를 시작하지 않고, 맥 연결이 끊기면 그 청크 줄을 남기지 않고 멈춘다. 둘 다 다음에
    같은 명령으로 이어 돌린다(T-209: 시간창 끝 07:00에 Ollama가 꺼져 실패 줄이 쌓이지 않게).

    tag_prompt는 2단계 프롬프트 판본(T-236). reuse_step1이면 2단계 조합에서 같은 모델·thinking·1단계 프롬프트의
    v1 2단계 줄(1단계 성공)이 있는 청크는 그 1단계 원본을 다시 쓴다(없으면 1단계부터).
    step1_tags(T-238, 함수 기본 keep, 명령줄 기본은 운영 기본 verify-all)가 keep이 아니면 2단계 조합에만 쓴다. reuse_step1이면 같은 2단계 판본의 keep 줄을 통째로 다시 쓰고
    (verify면 확인 호출만 새로), 없으면 두 단계부터 부른다.

    types(T-240)가 wide면 조합 키에 " types=wide"가 붙는다. reuse_step1이면 keep 줄은 같은 2단계 판본의 게임시스템만(system)
    keep 줄에서 1단계 원본과 게임시스템 2단계 응답을 다시 쓰고 넓힌 개념만 새로 묻는다. 확인 호출은 어느 조합이든 같은
    청크·같은 확인 프롬프트로 이미 한 짝이면 그 응답을 다시 쓴다(같은 짝을 두 번 묻지 않는다).

    glean(T-246)이면 1단계 뒤 놓친 게임시스템을 한 번 더 묻고(조합 키 " glean=on"), lines(T-246)면 2단계 user 글에 개념이 나온
    줄을 덧붙인다(" lines=on"). reuse_step1이면 glean은 같은 2단계 판본·범위·retype의 lines 끔 줄에서 1단계 원본과 2단계 응답을
    다시 쓰고 새로 더한 개념만 묻는다. lines는 2단계 글이 달라 1단계 원본만 다시 쓴다."""
    from app.config import Settings

    graph = Settings.from_env().common_graph()
    from app.extract_worker import extraction_system_prompt, make_ollama_chat

    prompts = list(prompts)
    systems = {p: extraction_system_prompt(graph, p) for p in prompts}
    steps = list(steps)
    vocab = build_extraction_config(graph)["vocabulary"]
    tag_system = tag_link_system_prompt(graph, tag_prompt) if "two" in steps else ""
    chunks = json.loads(Path(fixture).read_text(encoding="utf-8"))["chunks"][:limit]
    out_dir.mkdir(parents=True, exist_ok=True)
    rows_path, mem_path = out_dir / "rows.jsonl", out_dir / "memory.json"
    memory = json.loads(mem_path.read_text()) if mem_path.exists() else {}
    models = list(models)
    stop = False
    for model in models:
        for other in models:
            if other != model:
                unload(other, base)
        for think, prompt, step in [(t, p, st) for t in thinks for p in prompts for st in steps]:
            s1 = step1_tags if step == "two" else "keep"
            ty = types if step == "two" else "system"
            rt = retype and step == "two"
            gl, nl = glean and step == "two", lines and step == "two"
            key = combo_key(model, think, prompt, step, tag_prompt, s1, verify_prompt, ty, rt, gl, nl)
            reuse: dict[str, Mapping[str, Any]] = {}
            # 1단계 원본만 다시 쓰기(T-245): 같은 모델·thinking·1단계 프롬프트의 아무 2단계 줄. 2단계 판본이나 retype을 바꿔
            # 통째로 다시 쓸 줄(reuse)이 없을 때 1단계를 다시 부르지 않으려고 둔다
            step1_any: dict[str, Mapping[str, Any]] = {}
            if reuse_step1 and step == "two":
                for r in _load_rows(rows_path):
                    if (r.get("model") == model and r.get("think") == think and (r.get("prompt") or DEFAULT_PROMPT) == prompt
                            and r.get("steps") == "two" and not r.get("error") and "entitiesRaw" in r):
                        step1_any.setdefault(r["chunk"], r)
            step2_cache: dict[str, dict[str, Mapping[str, Any]]] = {}  # 청크 → 개념 → 이전 2단계 응답(T-240)
            if s1 == "keep" and ty != "system":
                src = combo_key(model, think, prompt, "two", tag_prompt)
            else:
                src = combo_key(model, think, prompt, "two", "v1" if s1 == "keep" else tag_prompt, types=ty)
            if reuse_step1 and step == "two" and src != key and not rt and not gl and not nl:
                reuse = {r["chunk"]: r for r in _load_rows(rows_path)
                         if r["combo"] == src and not r.get("error") and "entitiesRaw" in r}
                if s1 == "keep" and ty != "system":
                    step2_cache = {c: {x["entity"]: x for x in r.get("step2") or [] if not x.get("error")}
                                   for c, r in reuse.items()}
                if s1 == "verify-all" and ty == "system":  # 같은 청크의 verify 줄이 있으면 1단계 확인까지 다시 쓴다
                    vkey = combo_key(model, think, prompt, "two", tag_prompt, "verify", verify_prompt)
                    reuse.update({r["chunk"]: r for r in _load_rows(rows_path)
                                  if r["combo"] == vkey and not r.get("error") and "step1Verify" in r})
            if reuse_step1 and step == "two" and s1 in ("verify", "verify-all") and not reuse:
                # 확인 판본만 바꿔 재기(T-245): 같은 1단계·2단계 판본·개념 범위·retype의 다른 확인 판본 줄에서 1단계·2단계 원본만
                # 다시 쓰고 확인은 새로 부른다(2단계를 다시 부르지 않음)
                for r in _load_rows(rows_path):
                    if (r.get("model") == model and r.get("think") == think and (r.get("prompt") or DEFAULT_PROMPT) == prompt
                            and r.get("steps") == "two" and r.get("tagPrompt") == tag_prompt
                            and (r.get("tagTypes") or "system") == ty and bool(r.get("retype")) == rt
                            and bool(r.get("glean")) == gl and bool(r.get("nameLines")) == nl
                            and r.get("step1Tags") in ("verify", "verify-all") and r.get("verifyPrompt") != verify_prompt
                            and not r.get("error") and "entitiesRaw" in r and r["chunk"] not in reuse):
                        prev_row = {k: v for k, v in r.items()
                                    if k not in ("step1Verify", "step2Verify", "verifySeconds", "verifyPrompt", "step1Tags")}
                        prev_row["seconds"] = float(r.get("step1Seconds") or 0.0) + float(r.get("step2Seconds") or 0.0)
                        reuse[r["chunk"]] = prev_row
            if reuse_step1 and gl and not nl:
                # 놓친 게임시스템 다시 묻기(T-246): 같은 2단계 판본·범위·retype의 glean 끔 줄에서 1단계 원본과 2단계 응답을 다시
                # 쓰고(통째로 다시 쓸 줄이 없는 청크만), 새로 더한 개념만 2단계로 묻는다
                for r in _load_rows(rows_path):
                    if (r.get("model") == model and r.get("think") == think and (r.get("prompt") or DEFAULT_PROMPT) == prompt
                            and r.get("steps") == "two" and (r.get("tagPrompt") or "v1") == tag_prompt
                            and (r.get("tagTypes") or "system") == ty and bool(r.get("retype")) == rt
                            and not r.get("glean") and not r.get("nameLines") and not r.get("error")
                            and "entitiesRaw" in r and r["chunk"] not in reuse and r["chunk"] not in step2_cache):
                        step1_any[r["chunk"]] = r
                        step2_cache[r["chunk"]] = {x["entity"]: x for x in r.get("step2") or [] if not x.get("error")}
            verify_cache: dict[str, dict[tuple[str, str], Mapping[str, Any]]] = {}  # 청크 → 짝 → 이전 확인 응답(T-240)
            for r in _load_rows(rows_path):
                if r.get("verifyPrompt", "v1") == verify_prompt and r.get("think") == think:
                    for f in ("step1Verify", "step2Verify"):
                        for x in r.get(f) or []:
                            if not x.get("error") and x.get("content") is not None:
                                verify_cache.setdefault(r["chunk"], {})[(_norm_name(x["entity"]), x["label"])] = x
            todo = pending_chunks(chunks, _load_rows(rows_path), key)
            fails = sum(1 for r in _load_rows(rows_path) if r["combo"] == key and r.get("error"))
            if not todo or (early_stop and hopeless(fails, limit)):
                continue
            if deadline and datetime.now() >= deadline:
                print(f"[{key}] 마감 {deadline:%H:%M}이 지나 시작하지 않아요. 같은 명령으로 이어 돌려요.", flush=True)
                stop = True
                break
            chat = make_ollama_chat(base, model, systems[prompt], think)
            tag_chat = make_ollama_chat(base, model, tag_system, think) if step == "two" else None
            verify_chat = (make_ollama_chat(base, model, tag_verify_system_prompt(graph, verify_prompt), think)
                           if step == "two" and s1 in ("verify", "verify-all") else None)
            glean_chat = make_ollama_chat(base, model, glean_system_prompt(), think) if gl else None
            stop = False
            # drop을 keep 줄에서 만들 때는 모델 호출이 없다(T-238). 그때는 모델을 올리지 않는다
            offline = s1 == "drop" and all(c["id"] in reuse for c in todo)
            with MemorySampler(base) as mem:
                # 모델 올리기는 청크 시간에서 뺀다(짧은 글로 한 번 데움)
                warm = {"seconds": 0.0} if offline else run_one(chat, "메소는 메이플스토리의 게임 화폐이다.")
                print(f"[{key}] 데움 {warm['seconds']:.1f}초(적재 {warm.get('loadSeconds', 0):.1f}초)", flush=True)
                if warm.get("abort"):
                    print(f"[{key}] 데우기부터 연결·설정 오류라 멈춰요({warm['error']}). 모델을 받았는지 확인해 주세요.",
                          flush=True)
                    stop = True
                for c in ([] if stop else todo):
                    if deadline and datetime.now() >= deadline:
                        print(f"[{key}] 마감 {deadline:%H:%M}이 지나 멈춰요. 같은 명령으로 이어 돌려요.", flush=True)
                        stop = True
                        break
                    if tag_chat and s1 != "keep" and c["id"] in reuse:
                        r = {k: v for k, v in reuse[c["id"]].items() if k != "combo"}  # 1단계·2단계 원본 그대로(T-238)
                    else:
                        s1_row = reuse.get(c["id"]) if s1 == "keep" else None
                        if s1_row is None and (gl or not step2_cache.get(c["id"])):
                            s1_row = step1_any.get(c["id"])
                        r = (run_two(chat, tag_chat, c["text"], vocab, prompt, s1_row, ty, step2_cache.get(c["id"]), rt,
                                     glean_chat, nl)
                             if tag_chat else run_one(chat, c["text"]))
                    if verify_chat and not r.get("abort"):
                        # 새로 부른 run_two 결과에는 줄 메타가 없어 apply_steps가 한 단계 줄로 보고 2단계 연결을 확인하지 않았다
                        # (T-246에서 찾음). 확인 전에 판본·범위를 붙여 준다
                        r = {**r, "steps": step, "prompt": prompt, "tagPrompt": tag_prompt, "tagTypes": ty}
                        r = run_verify(verify_chat, c["text"], r, vocab, graph, prompt, step2=s1 == "verify-all",
                                       cache=verify_cache.get(c["id"]))
                    if r.get("abort"):
                        print(f"[{key}] {c['id']}: 맥 Ollama 연결·설정 오류라 멈춰요({r['error']}). 줄은 남기지 않았어요.",
                              flush=True)
                        stop = True
                        break
                    row = {"combo": key, "model": model, "think": think, "prompt": prompt, "steps": step,
                           "chunk": c["id"], **r,
                           **({"tagPrompt": tag_prompt, "step1Tags": s1, "tagTypes": ty} if step == "two" else {}),
                           **({"verifyPrompt": verify_prompt} if s1 in ("verify", "verify-all") else {})}
                    with rows_path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    two = (f" (1단계 {r['step1Seconds']:.1f}초 + 2단계 {len(r['step2'])}회 {r['step2Seconds']:.1f}초)"
                           if "step2" in r else "")
                    print(f"[{key}] {c['id']}: {r['seconds']:.1f}초{two} "
                          f"{'실패 ' + r['error'] if r.get('error') else 'ok'}", flush=True)
                    fails += bool(r.get("error"))
                    if early_stop and hopeless(fails, limit):
                        print(f"[{key}] 파싱 실패 {fails}개로 관문 탈락이 확정돼 이 조합을 멈춰요.", flush=True)
                        break
            prev = memory.get(key) or {}
            memory[key] = {"psSize": max(mem.ps_max, prev.get("psSize", 0)), "rss": max(mem.rss_max, prev.get("rss", 0))}
            mem_path.write_text(json.dumps(memory, indent=2))
            if stop:
                break
        if stop:
            try:  # 마감이면 모델을 내려 둔다. 연결이 끊긴 경우엔 실패해도 그냥 둔다
                unload(model, base)
            except Exception:
                pass
            return
        unload(model, base)


def report(out_dir: Path, limit: int | None = None,
           threshold: float = TAG_LINK_THRESHOLD, fixture: Path = FIXTURE,
           subject_mode: str = DEFAULT_SUBJECT_MATCH, agree: bool = False,
           denominator: str = "system", name_match: str = DEFAULT_NAME_MATCH) -> tuple[str, dict, str | None]:
    from app.config import Settings

    graph = Settings.from_env().common_graph()
    vocab = build_extraction_config(graph)["vocabulary"]
    seeds = [n["label"] for n in graph.get("nodes", [])]
    examples = {p: example_entity_names(p) for p in PROMPT_VARIANTS}
    known = graph_tag_pairs(graph)
    labels = load_tag_labels()
    rules = load_rule_systems(RULE_SYSTEMS, graph, name_match)
    chunks = {c["id"]: c for c in json.loads(Path(fixture).read_text(encoding="utf-8"))["chunks"][:limit]}
    by_combo: dict[str, list[dict]] = {}
    for r in _load_rows(out_dir / "rows.jsonl"):
        if r["chunk"] not in chunks:
            continue
        if not r.get("error"):
            text = chunks[r["chunk"]]["text"]
            ents, rels, info = apply_steps(r, text, vocab, graph, threshold, subject_mode, agree)
            r["metrics"] = chunk_metrics(text, ents, rels, vocab, seeds, examples[r.get("prompt") or DEFAULT_PROMPT], known,
                                         labels, r["chunk"], rules.get(r["chunk"], []))
            if info:
                r["step2Info"] = info
        by_combo.setdefault(r["combo"], []).append(r)
    order = [combo_key(m, t, p, st, tp, s1, vp, ty, rt) for m in MODELS for t in THINKS for p in PROMPT_VARIANTS
             for st in STEPS for tp in TAG_PROMPT_VARIANTS for ty in TAG_LINK_TYPE_MODES for rt in (False, True)
             for s1 in STEP1_TAG_MODES for vp in TAG_VERIFY_VARIANTS]
    order = list(dict.fromkeys(order))  # 한 단계는 2단계 판본과 상관없이 같은 키
    summaries = {k: summarize(by_combo[k]) for k in order + sorted(set(by_combo) - set(order)) if k in by_combo}
    mem_path = out_dir / "memory.json"
    memory = json.loads(mem_path.read_text()) if mem_path.exists() else {}
    (out_dir / "summary.json").write_text(json.dumps(summaries, ensure_ascii=False, indent=2))
    table = format_table(summaries, memory, denominator)
    two = {k: summarize_steps(by_combo[k], labels) for k in summaries if any(r.get("steps") == "two" for r in by_combo[k])}
    if two:
        table += "\n\n" + format_step_table(two, threshold)
        for k, v in two.items():
            summaries[k]["steps"] = v
        (out_dir / "summary.json").write_text(json.dumps(summaries, ensure_ascii=False, indent=2))
    return table, summaries, choose_default(summaries, denominator)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.ab_extract", description="20청크 추출 A/B(T-413)")
    ap.add_argument("--build-fixture", action="store_true", help="공식 페이지에서 청크 고정본을 다시 만든다(네트워크)")
    ap.add_argument("--build-holdout", action="store_true",
                    help="홀드아웃 고정본(가이드 20개 첫 청크, T-238)을 만든다(네트워크)")
    ap.add_argument("--report-only", action="store_true", help="저장한 결과로 표만")
    ap.add_argument("--models", default=",".join(MODELS))
    ap.add_argument("--think", default="off,on", help="off,on 중에서")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT,
                    help=f"추출 프롬프트 판본, 쉼표로 여러 개({','.join(PROMPT_VARIANTS)}, T-209)")
    ap.add_argument("--steps", default="one",
                    help="추출 단계, 쉼표로 여러 개(one = 추출 한 번, two = 추출 + 게임시스템마다 태그 연결, T-233)")
    ap.add_argument("--tag-threshold", type=float, default=TAG_LINK_THRESHOLD,
                    help="2단계 태그를 쓰는 confidence 문턱(표 계산에만 쓴다, --report-only로 바꿔 볼 수 있음)")
    ap.add_argument("--tag-prompt", default=DEFAULT_TAG_PROMPT,
                    help=f"2단계 태그 연결 프롬프트 판본({','.join(TAG_PROMPT_VARIANTS)}, T-236). v2 = 근거 대상(subject) 확인")
    ap.add_argument("--reuse-step1", action="store_true",
                    help="2단계 조합에서 같은 조합의 v1 2단계 줄이 있으면 1단계 원본을 다시 쓴다(2단계만 새로 부름, T-236)")
    ap.add_argument("--step1-tags", default=DEFAULT_STEP1_TAGS,
                    help=f"1단계 태그 관계 처리({','.join(STEP1_TAG_MODES)}, T-238). verify = 관계마다 확인 호출, drop = 2단계만")
    ap.add_argument("--verify-prompt", default=DEFAULT_TAG_VERIFY,
                    help=f"확인 호출 프롬프트 판본({','.join(TAG_VERIFY_VARIANTS)}, T-238). verify·verify-all에만 쓴다")
    ap.add_argument("--tag-types", default=DEFAULT_TAG_LINK_TYPES,
                    help=f"2단계로 물을 개념 범위({','.join(TAG_LINK_TYPE_MODES)}, T-240). wide = 규칙처럼 쓰인 아이템·지역·보스·재화도")
    ap.add_argument("--retype", default="off", choices=("on", "off"),
                    help="목록 밖 추상구조 중 글에 이름이 있는 것을 게임시스템으로 바꿔 2단계로 묻는다(T-245, 조합 키 retype=on)")
    ap.add_argument("--glean", default="off", choices=("on", "off"),
                    help="1단계 뒤 놓친 게임시스템(글이 규칙을 말하는데 안 뽑힌 것)을 한 번 더 묻고 2단계로 묻는다(T-246, 조합 키 glean=on)")
    ap.add_argument("--name-lines", default="off", choices=("on", "off"),
                    help="2단계 user 글에 개념 이름이 나온 줄을 덧붙인다(T-246, 조합 키 lines=on)")
    ap.add_argument("--subject-match", default=DEFAULT_SUBJECT_MATCH,
                    help=f"subject 맞추기({','.join(SUBJECT_MATCH_MODES)}, T-240, 표 계산에만 쓴다)")
    ap.add_argument("--agree", default="on" if DEFAULT_VERIFY_AGREE else "off", choices=("on", "off"),
                    help="verify-all에서 1단계 관계와 2단계 연결이 같은 짝은 확인 없이 남긴다(T-240, 운영 기본과 같게 on, 표 계산에만 쓴다)")
    ap.add_argument("--gate-denominator", default="system", choices=GATE_DENOMINATORS,
                    help="관문 맞는 연결률의 분모(T-242). system = 1단계가 뽑은 게임시스템, rule = 규칙을 말하는 게임시스템 손 표시"
                         "(tests/fixtures/ab_extract_rule_systems.json). 표 계산에만 쓴다")
    ap.add_argument("--name-match", default=DEFAULT_NAME_MATCH, choices=NAME_MATCH_MODES,
                    help="손 표시 시스템 이름 맞추기(T-246). strict = 같은 이름·별칭 또는 추출 이름 안에 표시 이름이 낱말로 듦, "
                         "loose = T-242 포함 규칙. 표 계산에만 쓴다")
    ap.add_argument("--fixture", default=str(FIXTURE), help="청크 고정본 경로(기본: 규칙 고를 때 쓴 20청크)")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--full", action="store_true", help="관문 탈락이 확정돼도 끝까지 돌린다(조기 중단 끔)")
    ap.add_argument("--until", default="", help="이 시각(HH:MM, 다음에 오는 것)부터 새 청크를 시작하지 않는다(T-209)")
    ap.add_argument("--out", default=str(OUT_DIR))
    ap.add_argument("--ollama", default=OLLAMA, help="맥 로컬 Ollama 주소(127.0.0.1만, 규칙 10)")
    args = ap.parse_args(argv)
    out_dir = Path(args.out)
    if args.build_holdout:
        data = build_fixture(HOLDOUT_FIXTURE, HOLDOUT_GUIDE_IDS, (), note=(
            "T-238 홀드아웃: 1단계 태그 관계 처리를 고를 때 안 본 공식 가이드 20개의 첫 청크(D-5). 청크는 운영 chunk_text(1200자). "
            "전문은 저장하지 않는다."))
        print(f"청크 {len(data['chunks'])}개를 {HOLDOUT_FIXTURE}에 저장했어요.")
        return 0
    if args.build_fixture:
        data = build_fixture()
        print(f"청크 {len(data['chunks'])}개를 {FIXTURE}에 저장했어요.")
        return 0
    if not args.report_only:
        thinks = [{"off": False, "on": True}[t.strip()] for t in args.think.split(",") if t.strip()]
        prompts = [p.strip() for p in args.prompt.split(",") if p.strip()]
        bad = [p for p in prompts if p not in PROMPT_VARIANTS]
        if bad:
            ap.error(f"--prompt는 {','.join(PROMPT_VARIANTS)} 중에서 골라 주세요: {','.join(bad)}")
        steps = [x.strip() for x in args.steps.split(",") if x.strip()]
        bad = [x for x in steps if x not in STEPS]
        if bad:
            ap.error(f"--steps는 {','.join(STEPS)} 중에서 골라 주세요: {','.join(bad)}")
        if args.verify_prompt not in TAG_VERIFY_VARIANTS:
            ap.error(f"--verify-prompt는 {','.join(TAG_VERIFY_VARIANTS)} 중에서 골라 주세요: {args.verify_prompt}")
        if args.step1_tags not in STEP1_TAG_MODES:
            ap.error(f"--step1-tags는 {','.join(STEP1_TAG_MODES)} 중에서 골라 주세요: {args.step1_tags}")
        if args.tag_types not in TAG_LINK_TYPE_MODES:
            ap.error(f"--tag-types는 {','.join(TAG_LINK_TYPE_MODES)} 중에서 골라 주세요: {args.tag_types}")
        if args.tag_prompt not in TAG_PROMPT_VARIANTS:
            ap.error(f"--tag-prompt는 {','.join(TAG_PROMPT_VARIANTS)} 중에서 골라 주세요: {args.tag_prompt}")
        try:
            deadline = deadline_from(datetime.now(), args.until) if args.until else None
        except ValueError as e:
            ap.error(str(e))
        run_ab([m.strip() for m in args.models.split(",") if m.strip()], thinks, args.limit, out_dir, args.ollama,
               early_stop=not args.full, prompts=prompts, deadline=deadline, steps=steps,
               tag_prompt=args.tag_prompt, reuse_step1=args.reuse_step1, step1_tags=args.step1_tags,
               fixture=Path(args.fixture), verify_prompt=args.verify_prompt, types=args.tag_types,
               retype=args.retype == "on", glean=args.glean == "on", lines=args.name_lines == "on")
    if args.subject_match not in SUBJECT_MATCH_MODES:
        ap.error(f"--subject-match는 {','.join(SUBJECT_MATCH_MODES)} 중에서 골라 주세요: {args.subject_match}")
    table, _, best = report(out_dir, args.limit, args.tag_threshold, Path(args.fixture), args.subject_match, args.agree == "on",
                               args.gate_denominator, args.name_match)
    print(table)
    print(f"기본값 후보: {best or '없음(관문을 넘은 조합 없음, 지금 기본값 유지)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
