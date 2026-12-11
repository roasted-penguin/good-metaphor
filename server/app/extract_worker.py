"""추출 큐 워커(T-414): 문서 청크를 맥 Ollama로 하나씩 추출해 LightRAG에 넣는다.

흐름(docs/architecture-lightrag.md "M2 맥 추출 노드", ADR 0006):
- 큐는 워크스페이스 폴더 안 `extract-queue.json`(원자적 쓰기, 경로는 seedmeta.safe_workspace_dir로만).
  청크: {id, docId, workspace, text, status: pending|running|done|failed, attempts, lastError, updatedAt, via,
  stale?}. id는 문서·글 내용 기준(위치 번호 없음, T-162). 같은 docId를 다시 넣으면 새 판본에 없는 청크 중
  pending·failed는 빼고 done·running은 stale로 남긴다(stale은 다시 추출하지 않음).
- 주기(기본 300초)마다, 시간창(EXTRACT_WINDOW) 안에서만 창을 연다. 창마다 맥에 `GET /api/tags`(2초).
  응답하면 pending·failed(attempts < 상한) 청크를 순서대로 하나씩(동시 1 = llm_model_max_async=1) 처리한다.
- 처리 순서: running 표시(attempts+1) → 추출 → 목록 밖 추상구조 버림(filter_extraction, 규칙 9)
  → 삽입 콜백 → done 표시. 맥 추출은 기본 2단계(EXTRACT_STEPS=two, T-233): (1) 엔티티·관계 추출 → 예시 베낌
  거름 → (2) 게임시스템 개념마다 통제 어휘 태그 연결만 짧은 프롬프트로 묻고, 확신 0.7 이상·근거 구절이 원문에
  있는 답만 `개념 → 태그` 관계로 더한다. one이면 (1)만(예시 베낌 거름도 없음, 옛 방식). 삽입이 끝나야 done이므로 맥이 꺼져도 청크를 잃지 않는다.
  삽입 뒤 done 표시 전에 프로세스가 죽으면 그 청크는 다시 처리된다. 삽입 쪽은 청크 id로 같은 청크를
  덮어쓰게 한다(T-421, LightRAG doc_id = 청크 id).
- 연결이 끊기거나 5xx면 그 청크를 failed로 두고 이번 창은 멈춘다(맥이 꺼진 것으로 보고 다음 창에 다시).
  4xx(모델 이름이 틀림 등)는 설정 오류라 청크를 이전 상태·시도 수로 되돌리고 창만 멈춘다.
  모델 응답 파싱 실패는 failed로 두고 다음 청크로 넘어간다.
- 프로세스가 죽어 running으로 남은 청크는 시작할 때 pending으로 되돌린다(recover_running, 시도 수는 그대로).
- 잠금: 큐 파일마다 옆 `extract-queue.lock`(fcntl.flock)을 읽고-고치고-쓰는 동안 쥔다. 복구·창 실행은
  작업 디렉터리의 `worker.lock`을 기다리지 않고 잡은 프로세스 하나만(두 번째 워커는 거절).
- 큐 파일이 깨진 워크스페이스는 그 워크스페이스만 건너뛰고 나머지는 계속한다.
- EXTRACT_FALLBACK=cloud: 맥 헬스체크가 실패했을 때만, 사용자 워크스페이스(대소문자 무시로 common_으로
  시작하지도(common- 포함) common 자체도 아님) 청크만, 하루(UTC) 상한까지 클라우드로 추출한다. 공통 워크스페이스는 늘 맥만
  (운영자 승인 흐름). 사용량 파일이 깨지면 그날은 상한에 닿은 것으로 본다(닫힘, T-162).

규칙 8: 호버 경로와 따로 돈다. 규칙 10: 맥 주소는 테일넷 주소만 설정에 둔다(키는 없다, 로그에 주소만).
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import fcntl
import hashlib
import json
import logging
import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Iterator, Mapping

import httpx

from app import seedmeta
from app.config import DEFAULT_EXTRACT_STEPS, EXTRACT_STEPS, Settings
from app.extract import (
    DEFAULT_PROMPT, DEFAULT_STEP1_TAGS, DEFAULT_SUBJECT_MATCH, DEFAULT_TAG_LINK_TYPES, DEFAULT_TAG_PROMPT, DEFAULT_TAG_VERIFY,
    DEFAULT_VERIFY_AGREE,
    STEP1_TAG_MODES, SUBJECT_MATCH_MODES, TAG_LINK_THRESHOLD, TAG_LINK_TYPE_MODES, build_extraction_config,
    concept_names, drop_step1_tag_relations, filter_example_copies, filter_extraction, merge_tag_links, parse_tag_links,
    parse_tag_verify, select_tag_links, step1_tag_relations, tag_link_additions, tag_link_system_prompt, tag_link_targets,
    tag_link_user, tag_verified, tag_verify_system_prompt, tag_verify_user,
)

log = logging.getLogger(__name__)

QUEUE_FILE = "extract-queue.json"
# 큐 파일 옆 잠금(읽고-고치고-쓰기를 프로세스 사이에도 하나씩)
QUEUE_LOCK_FILE = "extract-queue.lock"
# 작업 디렉터리의 워커 잠금(running 복구·창 실행은 한 프로세스만)
WORKER_LOCK_FILE = "worker.lock"
# 클라우드 대체 사용 수(하루 상한). 사용자 워크스페이스 전체에 걸린 상한이라 작업 디렉터리 바로 아래에 둔다
USAGE_FILE = "extract-usage.json"
# T-421 전 기본 삽입: 추출 결과를 워크스페이스 폴더 아래 청크별 파일로 남긴다
RESULTS_DIR = "extract-results"

CHUNK_SIZE = 1200
CHUNK_OVERLAP = 100
HEALTH_TIMEOUT_S = 2.0
# 맥 추출 요청(architecture: 타임아웃 600초, num_ctx 16384)
EXTRACT_TIMEOUT_S = 600.0
EXTRACT_CONNECT_TIMEOUT_S = 5.0
EXTRACT_NUM_CTX = 16384
ERROR_MAX_LEN = 200
# 종료(취소) 때 진행 중인 큐 스레드 작업을 기다리는 상한(초). 그동안 worker.lock을 쥐고 있는다(T-161)
THREAD_DRAIN_TIMEOUT_S = 10.0

STATUSES = ("pending", "running", "done", "failed")

Extractor = Callable[[str], Awaitable[tuple[list[Any], list[Any]]]]
Inserter = Callable[[dict, list, list], Awaitable[None]]


class QueueError(RuntimeError):
    """큐 파일이 깨졌을 때. 조용히 비우지 않고 멈춘다(청크를 잃지 않게)."""


class EmptyDocumentError(ValueError):
    """넣을 청크가 없는 빈 문서(T-162). 같은 docId의 기존 청크를 낡은 것으로 지우지 않게 거절한다."""


class ExtractConnectionError(RuntimeError):
    """맥(또는 클라우드)에 닿지 못함. 이번 창을 멈춘다."""


class ExtractConfigError(RuntimeError):
    """맥 Ollama가 4xx로 답함(모델 이름이 틀림 등). 청크 탓이 아니라 시도 수를 쓰지 않고 창을 멈춘다."""


class ExtractParseError(ValueError):
    """모델 응답이 엔티티·관계 JSON이 아님. 그 청크만 실패로 두고 계속한다."""


# ── 청크 나누기 ─────────────────────────────────────


def _split_long(p: str, size: int, overlap: int) -> list[str]:
    step = max(1, size - overlap)
    out = []
    for i in range(0, len(p), step):
        out.append(p[i:i + size])
        if i + size >= len(p):
            break
    return out


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """단순 문단 기준 청크: 빈 줄로 문단을 나누고 size자까지 채운다. 다음 청크는 앞 청크 끝 overlap자로 시작한다.

    size보다 긴 문단은 글자 수로 자른다(조각끼리도 overlap자 겹침).
    """
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    pieces: list[str] = []
    for p in paras:
        pieces.extend([p] if len(p) <= size else _split_long(p, size, overlap))
    chunks: list[str] = []
    cur = ""
    for piece in pieces:
        if not cur:
            cur = piece
            continue
        joined = f"{cur}\n\n{piece}"
        if len(joined) <= size:
            cur = joined
            continue
        chunks.append(cur)
        with_tail = f"{cur[-overlap:]}\n\n{piece}" if overlap > 0 else piece
        cur = with_tail if len(with_tail) <= size else piece
    if cur:
        chunks.append(cur)
    return chunks


def _sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def chunk_id(doc_id: str, text: str) -> str:
    """같은 문서·같은 글이면 같은 id(T-162, 위치 번호 없음). 문서 앞부분을 고쳐도 바뀌지 않은 청크는 같은 id라
    다시 넣지 않는다. 파일 이름으로 써도 안전한 글자만(`<문서 sha1 10자>-<글 sha1 16자>`)."""
    return f"{_sha(doc_id)[:10]}-{_sha(text)[:16]}"


# 청크 id는 chunk_id()가 만든 모양(소문자 16진수·숫자·-)만. 결과 파일 이름으로 쓰므로 경로 글자를 막는다.
# T-162 전 형식(`<10>-<4자리 번호>-<10>`)도 같은 패턴이라 이미 있는 큐 파일도 그대로 읽힌다
CHUNK_ID_RE = re.compile(r"^[0-9a-f]+(?:-[0-9a-f]+)*$")


def valid_chunk_id(cid: Any) -> bool:
    return isinstance(cid, str) and len(cid) <= 64 and bool(CHUNK_ID_RE.fullmatch(cid))


def result_name(cid: str) -> str:
    if not valid_chunk_id(cid):
        raise ValueError(f"청크 id 모양이 안전하지 않아요: {cid!r}")
    return cid


# ── 스레드 실행 ──────────────────────────────────────


async def _in_thread(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """큐 잠금·파일 입출력을 이벤트 루프 밖 스레드에서(서버의 호버 응답을 막지 않게, T-161).

    취소(서버 종료)되면 그 스레드가 끝날 때까지(최대 THREAD_DRAIN_TIMEOUT_S) 기다린 뒤 취소를 올린다.
    그래야 worker.lock을 푼 뒤에 스레드가 큐·결과 파일을 고치지 않는다(--once·seed --reset과 겹치지 않게).
    """
    fut = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        if not fut.done():
            log.info("추출 워커: 종료 중이라 진행 중인 큐 작업이 끝나길 기다려요(최대 %.0f초).", THREAD_DRAIN_TIMEOUT_S)
            done, _ = await asyncio.wait({fut}, timeout=THREAD_DRAIN_TIMEOUT_S)
            if not done:
                log.warning("추출 워커: 큐 작업이 %.0f초 안에 끝나지 않아 그대로 멈춰요(처리 중 청크는 다음 시작 때 복구).",
                            THREAD_DRAIN_TIMEOUT_S)
        if fut.done() and not fut.cancelled():
            fut.exception()  # 결과는 버린다(경고 '예외를 읽지 않음' 막기)
        raise


# ── 큐 파일·잠금 ─────────────────────────────────────


def _ws_dir(settings: Settings, workspace: str) -> Path:
    """워크스페이스 폴더(작업 디렉터리 바로 아래, 심볼릭 링크 거절). 이름이 안전하지 않으면 WorkspaceError."""
    seedmeta.validate_workspace(workspace)
    return seedmeta.safe_workspace_dir(dataclasses.replace(settings, workspace=workspace))


def queue_path(settings: Settings, workspace: str) -> Path:
    return _ws_dir(settings, workspace) / QUEUE_FILE


@contextmanager
def _flock(path: Path, mode: int) -> Iterator[None]:
    """잠금 파일에 fcntl.flock. 같은 프로세스의 다른 스레드도(파일을 따로 여니까) 서로 기다린다."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, mode)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


@contextmanager
def queue_lock(settings: Settings, workspace: str, shared: bool = False) -> Iterator[None]:
    """큐 파일 옆 잠금(`extract-queue.lock`). 큐를 읽고-고치고-쓰는 동안 쥔다(프로세스 사이에도).

    읽기만 할 때는 shared=True. 워크스페이스 폴더가 아직 없으면 읽을 것도 없으니 폴더를 만들지 않는다.
    같은 스레드에서 겹쳐 잡지 않는다(교착).
    """
    d = _ws_dir(settings, workspace)
    if shared and not d.is_dir():
        yield
        return
    d.mkdir(parents=True, exist_ok=True)
    with _flock(d / QUEUE_LOCK_FILE, fcntl.LOCK_SH if shared else fcntl.LOCK_EX):
        yield


class WorkerLocked(RuntimeError):
    """다른 워커(루프나 --once)가 이미 돌고 있음."""


@contextmanager
def worker_lock(settings: Settings) -> Iterator[None]:
    """작업 디렉터리의 `worker.lock`을 기다리지 않고 잡는다. 이미 잡혀 있으면 WorkerLocked.

    running 복구(recover_running)와 창 실행은 이 잠금을 쥔 프로세스에서만 한다. 그래야 다른 워커가
    처리 중인 청크를 pending으로 돌려 두 번 처리하지 않는다. --enqueue·--status는 큐 잠금만 쓴다.
    """
    base = Path(settings.lightrag_working_dir).resolve()
    base.mkdir(parents=True, exist_ok=True)
    fd = os.open(base / WORKER_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise WorkerLocked("다른 추출 워커가 이미 돌고 있어요. 그 워커가 끝난 뒤 다시 해 주세요.") from e
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _read_queue(settings: Settings, workspace: str) -> list[dict]:
    """잠금 없이 읽는다(부르는 쪽이 queue_lock을 쥔다). 없으면 빈 목록, 깨졌으면 QueueError."""
    path = queue_path(settings, workspace)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise QueueError(f"추출 큐 파일을 읽지 못했어요({workspace}/{QUEUE_FILE}). 고치거나 지운 뒤 다시 넣어 주세요.") from e
    chunks = data.get("chunks") if isinstance(data, dict) else None
    if not isinstance(chunks, list) or not all(isinstance(c, dict) for c in chunks):
        raise QueueError(f"추출 큐 파일 모양이 달라요({workspace}/{QUEUE_FILE}).")
    return chunks


def _write_queue(settings: Settings, workspace: str, chunks: list[dict]) -> None:
    """잠금 없이 원자적으로 쓴다(부르는 쪽이 queue_lock을 쥔다)."""
    path = queue_path(settings, workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    seedmeta.atomic_write_json(path, {"version": 1, "chunks": chunks})


def load_queue(settings: Settings, workspace: str) -> list[dict]:
    """큐의 청크 목록(파일 순서). 파일이 없으면 빈 목록, 깨졌으면 QueueError."""
    with queue_lock(settings, workspace, shared=True):
        return _read_queue(settings, workspace)


def save_queue(settings: Settings, workspace: str, chunks: list[dict]) -> None:
    with queue_lock(settings, workspace):
        _write_queue(settings, workspace, chunks)


def _mutate(settings: Settings, workspace: str, fn: Callable[[list[dict]], tuple[bool, Any]]) -> Any:
    """잠금을 쥔 채 읽고 fn(chunks) → (바뀜, 결과), 바뀌었으면 쓴다."""
    with queue_lock(settings, workspace):
        chunks = _read_queue(settings, workspace)
        changed, result = fn(chunks)
        if changed:
            _write_queue(settings, workspace, chunks)
        return result


def _iso(now: datetime | None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")


def enqueue(settings: Settings, workspace: str, doc_id: str, text: str,
            now: datetime | None = None) -> dict[str, int]:
    """문서를 청크로 나눠 pending으로 넣는다. 반환: {added, removed, stale}.

    - 이미 있는 청크 id는 건너뛴다. 같은 문서 안 똑같은 글의 청크는 하나만(id가 같다).
    - 같은 docId를 다시 넣으면(T-162) 새 청크 집합에 없는 그 문서의 기존 청크 중 pending·failed는 큐에서 뺀다
      (처리 전이라 버려도 됨). done·running은 남기고 `stale: true`로 표시한다(LightRAG에서 지우기는 T-421
      `adelete_by_doc_id`). 낡았던 청크가 새 판본에 다시 있으면 표시를 지운다.
    """
    parts = chunk_text(text)
    if not parts:
        # 빈 문서로 다시 넣으면 그 문서의 청크가 전부 낡은 것이 되므로 큐를 건드리지 않고 거절한다
        raise EmptyDocumentError("빈 문서는 넣을 수 없어요.")

    def add(chunks: list[dict]) -> tuple[bool, dict[str, int]]:
        new_ids: list[tuple[str, str]] = []
        seen: set[str] = set()
        for part in parts:
            cid = chunk_id(doc_id, part)
            if cid not in seen:
                seen.add(cid)
                new_ids.append((cid, part))
        removed = stale = 0
        changed = False
        kept: list[dict] = []
        for c in chunks:
            if c.get("docId") != doc_id:
                kept.append(c)
                continue
            if c.get("id") in seen:
                if c.get("stale"):
                    c.pop("stale", None)
                    c["updatedAt"] = _iso(now)
                    changed = True
                kept.append(c)
                continue
            if c.get("status") in ("done", "running"):
                if not c.get("stale"):
                    c.update(stale=True, updatedAt=_iso(now))
                    stale += 1
                kept.append(c)
            else:
                removed += 1
        chunks[:] = kept
        have = {c.get("id") for c in chunks}
        added = 0
        for cid, part in new_ids:
            if cid in have:
                continue
            chunks.append({"id": cid, "docId": doc_id, "workspace": workspace, "text": part, "status": "pending",
                           "attempts": 0, "lastError": None, "updatedAt": _iso(now), "via": None})
            have.add(cid)
            added += 1
        result = {"added": added, "removed": removed, "stale": stale}
        return changed or any(result.values()), result

    return _mutate(settings, workspace, add)


def _update(settings: Settings, workspace: str, cid: str, now: datetime | None, **fields: Any) -> dict:
    """청크 하나를 고쳐 바로 저장한다(잠금 안에서 다시 읽어 다른 변경을 덮지 않게)."""

    def upd(chunks: list[dict]) -> tuple[bool, dict]:
        for c in chunks:
            if c.get("id") == cid:
                c.update(fields, updatedAt=_iso(now))
                return True, dict(c)
        raise QueueError(f"큐에서 청크를 찾지 못했어요: {cid}")

    return _mutate(settings, workspace, upd)


def recover_running(settings: Settings, workspaces: Iterable[str], now: datetime | None = None) -> int:
    """시작할 때: 프로세스가 죽어 running으로 남은 청크를 pending으로 되돌린다(시도 수는 그대로). 되돌린 수.

    worker_lock을 쥔 프로세스에서만 부른다. 큐 파일이 깨진 워크스페이스는 기록하고 건너뛴다.
    """
    total = 0
    for ws in workspaces:
        def rec(chunks: list[dict]) -> tuple[bool, int]:
            n = 0
            for c in chunks:
                if c.get("status") == "running":
                    c.update(status="pending", updatedAt=_iso(now))
                    n += 1
            return n > 0, n

        try:
            n = _mutate(settings, ws, rec)
        except QueueError as e:
            log.error("추출 큐 %s: 복구를 건너뛰어요: %s", ws, e)
            continue
        if n:
            log.warning("추출 큐 %s: 처리 중 멈춘 청크 %d개를 다시 대기로 돌렸어요.", ws, n)
        total += n
    return total


def is_given_up(c: Mapping[str, Any], max_attempts: int) -> bool:
    """시도 수가 상한에 닿은 청크(failed, 또는 처리 중 죽기를 되풀이해 pending으로 돌아온 것)."""
    return c.get("status") in ("pending", "failed") and int(c.get("attempts") or 0) >= max_attempts


def status_counts(settings: Settings, workspace: str, max_attempts: int) -> dict[str, int]:
    counts = {s: 0 for s in STATUSES}
    counts["gaveUp"] = 0
    chunks = load_queue(settings, workspace)
    for c in chunks:
        st = c.get("status")
        counts[st] = counts.get(st, 0) + 1
        if is_given_up(c, max_attempts):
            counts["gaveUp"] += 1
    counts["total"] = len(chunks)
    return counts


def is_common(workspace: str) -> bool:
    """공통 워크스페이스인지(T-162): 대소문자 무시로 `common_`·`common-`으로 시작하거나 이름이 `common` 자체.
    공통은 클라우드로 보내지 않으므로(운영자 승인 흐름) 애매하면 공통 쪽으로 본다."""
    name = workspace.casefold()
    return name == "common" or name.startswith(("common_", "common-"))


# ── 시간창 ───────────────────────────────────────────

_WINDOW_RE = re.compile(r"^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$")


def parse_windows(spec: str) -> list[tuple[time, time]]:
    """"12:10-13:00,23:00-07:00" → [(시작, 끝)]. 비우면 빈 목록(늘 열림). 끝이 시작보다 이르면 자정을 넘는다."""
    out = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        m = _WINDOW_RE.match(part)
        if not m:
            raise ValueError(f"EXTRACT_WINDOW 형식은 HH:MM-HH:MM(쉼표로 여러 개)이에요: {part!r}")
        h1, m1, h2, m2 = map(int, m.groups())
        try:
            out.append((time(h1, m1), time(h2, m2)))
        except ValueError as e:
            raise ValueError(f"EXTRACT_WINDOW 시각이 잘못됐어요: {part!r}") from e
    return out


def in_window(now: datetime, windows: list[tuple[time, time]]) -> bool:
    if not windows:
        return True
    t = now.time().replace(tzinfo=None)
    for start, end in windows:
        if start <= end:
            if start <= t < end:
                return True
        elif t >= start or t < end:
            return True
    return False


def _utc_date(now: datetime) -> str:
    aware = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).date().isoformat()


# ── 헬스체크·추출 함수 ─────────────────────────────────


async def health(ollama_url: str, timeout: float = HEALTH_TIMEOUT_S) -> bool:
    """맥 Ollama가 답하는지(`GET /api/tags`). 주소가 비면 False(워커 꺼짐)."""
    if not ollama_url:
        return False
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            res = await client.get(ollama_url.rstrip("/") + "/api/tags")
        return res.status_code == 200
    except (httpx.HTTPError, OSError):
        return False


def extraction_system_prompt(graph: Mapping[str, Any], prompt: str = DEFAULT_PROMPT) -> str:
    """T-412 추출 설정(유형 안내·통제 어휘·용어 사전·예시)으로 만든 Ollama /api/chat system 프롬프트.

    prompt는 판본(app.extract.PROMPT_VARIANTS). 운영 워커는 기본 v1, v2는 A/B 하네스에서만 쓴다(T-209)."""
    cfg = build_extraction_config(graph, prompt)
    examples = "\n\n".join(cfg["prompt_overrides"]["entity_extraction_json_examples"])
    return "\n".join([
        "너는 메이플스토리 문서에서 엔티티와 관계를 뽑는다. 입력에 없는 사실은 지어내지 않는다.",
        f"출력 언어: {cfg['addon_params']['language']}.",
        'JSON 객체 하나만 출력한다: {"entities": [{"name", "type", "description"}], '
        '"relationships": [{"source", "target", "keywords", "description"}]}',
        "",
        cfg["addon_params"]["entity_types_guidance"],
        "",
        examples,
    ])


def _json_candidates(s: str) -> Iterator[str]:
    """JSON으로 읽어 볼 글 후보: 통째로 → 코드 펜스 안 → 처음 `{`부터 마지막 `}`까지.

    JSON 모드(format)를 못 쓰는 Ollama 러너(MLX)는 펜스·앞뒤 설명을 붙이기도 해서 뒤 두 후보를 둔다(T-413).
    """
    yield s
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", s, re.S)
    if fence:
        yield fence.group(1)
    start, end = s.find("{"), s.rfind("}")
    if 0 <= start < end:
        yield s[start:end + 1]


def parse_extraction(content: str) -> tuple[list[dict], list[dict]]:
    """모델 응답 글 → (엔티티, 관계). JSON 객체가 아니면 ExtractParseError."""
    s = (content or "").strip()
    data: Any = None
    for cand in _json_candidates(s):
        try:
            data = json.loads(cand)
        except ValueError:
            continue
        if isinstance(data, dict):
            break
    else:
        if data is None:
            raise ExtractParseError("모델 응답이 JSON이 아니에요.")
    if not isinstance(data, dict):
        raise ExtractParseError("모델 응답이 JSON 객체가 아니에요.")
    ents = data.get("entities") or []
    rels = data.get("relationships") or []
    if not isinstance(ents, list) or not isinstance(rels, list):
        raise ExtractParseError("모델 응답 JSON에 entities·relationships 배열이 없어요.")
    return [e for e in ents if isinstance(e, dict)], [r for r in rels if isinstance(r, dict)]


def ollama_chat_body(model: str, system: str, text: str, think: bool) -> dict[str, Any]:
    """맥 Ollama `/api/chat` 요청 본문(JSON 모드, 스트리밍 끔). A/B 하네스(tools/ab_extract.py)도 같은 본문을 쓴다."""
    return {"model": model, "stream": False, "format": "json", "think": think,
            "options": {"num_ctx": EXTRACT_NUM_CTX},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]}


# Ollama MLX 러너(nvfp4 safetensors 모델, 0.40)는 JSON 모드를 못 해 501과 이 오류 글로 답한다(T-413 실측)
NO_STRUCTURED_OUTPUT = "structured output is unavailable"


def _no_structured_output(res: httpx.Response) -> bool:
    if res.status_code != 501:
        return False
    try:
        return NO_STRUCTURED_OUTPUT in str(res.json().get("error", ""))
    except ValueError:
        return False


def make_ollama_chat(ollama_url: str, model: str, system: str, think: bool = False,
                     timeout: float = EXTRACT_TIMEOUT_S) -> Callable[[str], Awaitable[dict]]:
    """맥 Ollama `/api/chat`를 한 번 부르고 응답 JSON(dict)을 돌려주는 함수. 오류는 워커 예외로 바꾼다.

    모델이 JSON 모드를 못 하면(501 structured output is unavailable) format 없이 한 번 더 보내고,
    이 함수로는 그 뒤로도 format 없이 보낸다. 응답 파싱은 parse_extraction이 펜스·앞뒤 글을 견딘다.
    """
    url = (ollama_url or "").rstrip("/") + "/api/chat"
    state = {"format": True}

    async def post(body: dict) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=EXTRACT_CONNECT_TIMEOUT_S)) as client:
                return await client.post(url, json=body)
        except (httpx.HTTPError, OSError) as e:
            raise ExtractConnectionError(f"맥 Ollama 연결이 끊겼어요({type(e).__name__}).") from e

    async def chat(text: str) -> dict:
        body = ollama_chat_body(model, system, text, think)
        if not state["format"]:
            body.pop("format")
        res = await post(body)
        if state["format"] and _no_structured_output(res):
            state["format"] = False
            log.warning("맥 Ollama 모델 %s가 JSON 모드를 못 해요. format 없이 보내요.", model)
            body.pop("format")
            res = await post(body)
        if 400 <= res.status_code < 500:
            raise ExtractConfigError(f"맥 Ollama 설정 오류({res.status_code}): EXTRACT_MODEL·주소를 확인해 주세요.")
        if res.status_code >= 500:
            raise ExtractConnectionError(f"맥 Ollama가 {res.status_code}로 답했어요.")
        try:
            data = res.json()
            data["message"]["content"]
        except (ValueError, KeyError, TypeError) as e:
            raise ExtractParseError("Ollama 응답 JSON 모양이 달라요.") from e
        return data

    chat.json_mode = lambda: state["format"]  # type: ignore[attr-defined]  # A/B 하네스가 JSON 모드였는지 기록(T-209)
    return chat


def make_ollama_extractor(ollama_url: str, model: str, graph: Mapping[str, Any], think: bool = False,
                          timeout: float = EXTRACT_TIMEOUT_S, steps: str = DEFAULT_EXTRACT_STEPS,
                          threshold: float = TAG_LINK_THRESHOLD, tag_prompt: str = DEFAULT_TAG_PROMPT,
                          step1_tags: str = DEFAULT_STEP1_TAGS, verify_prompt: str = DEFAULT_TAG_VERIFY,
                          tag_types: str = DEFAULT_TAG_LINK_TYPES, subject_match: str = DEFAULT_SUBJECT_MATCH,
                          agree: bool = DEFAULT_VERIFY_AGREE) -> Extractor:
    """맥 Ollama `/api/chat`(JSON 모드, 스트리밍 끔)으로 청크 하나를 추출하는 함수.

    steps="two"(기본, T-233): 1단계 추출 → 예시 베낌 거름(filter_example_copies) → 게임시스템 개념마다
    (tag_link_targets) 2단계 태그 연결 호출 → select_tag_links(threshold, 근거 구절 확인, 통제 어휘만) →
    겹치지 않게 더함(merge_tag_links). A/B 하네스(tools.ab_extract --steps two)와 같은 함수들이다.
    2단계 응답이 JSON이 아니면 그 개념만 연결 없이 넘어간다(청크 실패 아님). 2단계 연결 끊김·4xx는 1단계와 같이
    워커 예외로 올라가 청크 실패·창 멈춤이 된다.
    tag_prompt="v2"(T-236, 기본)면 2단계 답의 subject가 물은 개념 이름·별칭과 맞을 때만 쓴다. "v1"이면 T-233 그대로.
    step1_tags(T-238, 2단계일 때만): keep = 1단계가 만든 게임 개념 → 추상구조 관계 그대로, verify = 관계마다 확인 호출
    (tag_verify_system_prompt)로 ok·확신·근거 구절·subject가 맞는 것만 남김(확인 응답이 JSON이 아니면 버림),
    drop = 1단계 태그 관계를 모두 버리고 2단계 연결만, verify-all(기본) = verify + 2단계가 고른 연결도 같은 확인.
    verify_prompt는 확인 호출 프롬프트 판본(tag_verify_system_prompt).
    T-240: tag_types는 2단계로 물을 개념 범위(tag_link_targets, wide = 규칙처럼 쓰인 아이템·지역·재화도), subject_match는
    2단계 답·확인 답의 subject 맞추기(subject_matches), agree는 verify-all에서 1단계 관계와 2단계 연결이 같은 짝(두 호출이
    따로 같은 연결을 냄)을 확인 호출 없이 남긴다. 같은 짝은 한 청크에서 한 번만 확인한다."""
    if steps not in EXTRACT_STEPS:
        raise ValueError(f"steps는 {', '.join(EXTRACT_STEPS)} 중 하나여야 해요: {steps!r}")
    if step1_tags not in STEP1_TAG_MODES:
        raise ValueError(f"step1_tags는 {', '.join(STEP1_TAG_MODES)} 중 하나여야 해요: {step1_tags!r}")
    if tag_types not in TAG_LINK_TYPE_MODES:
        raise ValueError(f"tag_types는 {', '.join(TAG_LINK_TYPE_MODES)} 중 하나여야 해요: {tag_types!r}")
    if subject_match not in SUBJECT_MATCH_MODES:
        raise ValueError(f"subject_match는 {', '.join(SUBJECT_MATCH_MODES)} 중 하나여야 해요: {subject_match!r}")
    chat = make_ollama_chat(ollama_url, model, extraction_system_prompt(graph), think, timeout)
    if steps == "one":
        async def extract_one(text: str) -> tuple[list[Any], list[Any]]:
            data = await chat(text)
            return parse_extraction(data["message"]["content"])

        return extract_one

    tag_chat = make_ollama_chat(ollama_url, model, tag_link_system_prompt(graph, tag_prompt), think, timeout)
    verify_chat = (make_ollama_chat(ollama_url, model, tag_verify_system_prompt(graph, verify_prompt), think, timeout)
                   if step1_tags in ("verify", "verify-all") else None)
    vocabulary = build_extraction_config(graph)["vocabulary"]

    async def confirmed(text: str, name: str, label: str, seen: dict[tuple[str, str], bool]) -> bool:
        """(개념, 라벨) 확인 호출 한 번(T-238). 응답이 JSON이 아니면 확인 못 한 것으로 버린다. seen으로 같은 짝은 한 번만."""
        key = (name, label)
        if key not in seen:
            reply = await verify_chat(tag_verify_user(text, name, label, graph))
            try:
                ans = parse_tag_verify(reply["message"]["content"])
                seen[key] = tag_verified(ans, text, concept_names(name, graph), threshold, subject_match) is None
            except ValueError:
                log.info("추출: '%s' → '%s' 확인 응답이 JSON이 아니라 버려요.", name, label)
                seen[key] = False
        return seen[key]

    async def extract_two(text: str) -> tuple[list[Any], list[Any]]:
        data = await chat(text)
        ents, rels = parse_extraction(data["message"]["content"])
        ents, rels, dropped = filter_example_copies(text, ents, rels)
        if dropped:
            log.info("추출: 프롬프트 예시를 베낀 엔티티 %d개를 버렸어요(%s).", len(dropped), ", ".join(dropped)[:120])
        # 2단계: 개념마다 태그 연결(subject 확인까지). 확인(verify-all)은 1단계 관계와 겹치는지 본 뒤에 한다
        picks: list[tuple[str, list[dict[str, Any]]]] = []
        for ent in tag_link_targets(ents, rels, vocabulary, tag_types, text):
            reply = await tag_chat(tag_link_user(text, ent))
            try:
                items = parse_tag_links(reply["message"]["content"])
            except ValueError:
                log.info("추출: '%s' 태그 연결 응답이 JSON이 아니라 건너뛰어요.", ent["name"])
                continue
            names = concept_names(ent["name"], graph) if tag_prompt != "v1" else None  # v2·v3는 subject 확인
            picked, _ = select_tag_links(items, text, vocabulary, threshold, subject_names=names,
                                         subject_mode=subject_match)
            picks.append((ent["name"], picked))
        # 1단계 태그 관계 처리(T-238)
        seen: dict[tuple[str, str], bool] = {}
        agreed: set[tuple[str, str]] = set()
        if step1_tags != "keep":
            pairs = step1_tag_relations(ents, rels, vocabulary)
            if agree and step1_tags == "verify-all":  # 두 호출이 같은 짝을 냄 → 확인 없이 남김(T-240)
                agreed = set(pairs) & {(n, p["label"]) for n, ps in picks for p in ps}
            keep: list[tuple[str, str]] = []
            if verify_chat is not None:
                for name, label in pairs:
                    if (name, label) in agreed or await confirmed(text, name, label, seen):
                        keep.append((name, label))
            rels = drop_step1_tag_relations(rels, vocabulary, keep)
        add_e: list[dict] = []
        add_r: list[dict] = []
        for name, picked in picks:
            if step1_tags == "verify-all":  # 2단계 연결도 확인(T-238)
                picked = [p for p in picked
                          if (name, p["label"]) in agreed or await confirmed(text, name, p["label"], seen)]
            e2, r2 = tag_link_additions(name, picked, graph)
            add_e += e2
            add_r += r2
        ents, rels, _ = merge_tag_links(ents, rels, add_e, add_r)
        return ents, rels

    return extract_two


def make_cloud_extractor(llm: Any, graph: Mapping[str, Any]) -> Extractor:
    """서버 LLM(app.llm, 기본 Gemini)으로 추출하는 함수. 클라우드 대체(EXTRACT_FALLBACK=cloud)에서만 쓴다.

    타임아웃은 llm을 만들 때 정한다(_default_cloud: EXTRACT_CLOUD_TIMEOUT_S, T-162)."""
    from app.llm import LLMError

    system = extraction_system_prompt(graph)

    async def extract(text: str) -> tuple[list[Any], list[Any]]:
        try:
            content = await llm.complete(system, text, json=True)
        except LLMError as e:
            if 400 <= e.status < 500:
                # 키·모델·한도 같은 설정 문제. 청크 탓이 아니라 시도 수·하루 사용 수를 쓰지 않는다
                raise ExtractConfigError(f"클라우드 추출 설정 오류({e.status}): GEMINI_API_KEY·모델을 확인해 주세요.") from e
            raise ExtractConnectionError(f"클라우드 추출 실패: {e}"[:ERROR_MAX_LEN]) from e
        return parse_extraction(content)

    return extract


def make_result_writer(settings: Settings) -> Inserter:
    """T-421 전 기본 삽입: 추출 결과를 `<워크스페이스>/extract-results/<청크 id>.json`에 원자적으로 쓴다.

    청크 id는 안전한 모양만(아니면 ValueError). 워커는 chunk["workspace"]를 지금 처리 중인 워크스페이스로 채워 넘긴다.
    """

    def write_sync(chunk: dict, entities: list, relationships: list) -> None:
        name = result_name(chunk["id"])
        d = _ws_dir(settings, chunk["workspace"]) / RESULTS_DIR
        d.mkdir(parents=True, exist_ok=True)
        seedmeta.atomic_write_json(d / f"{name}.json", {
            "id": chunk["id"], "docId": chunk["docId"], "workspace": chunk["workspace"],
            "entities": entities, "relationships": relationships})

    async def write(chunk: dict, entities: list, relationships: list) -> None:
        # 파일 쓰기는 이벤트 루프 밖 스레드에서(서버 안에서 돌 때 호버 응답을 막지 않게, T-161)
        await _in_thread(write_sync, chunk, entities, relationships)

    return write


# ── 클라우드 사용 수 ───────────────────────────────────


def _usage_path(settings: Settings) -> Path:
    return Path(settings.lightrag_working_dir).resolve() / USAGE_FILE


# 사용량 파일이 깨졌을 때 read_cloud_usage가 돌려주는 값(어떤 상한보다도 크다 = 그날 클라우드 대체 안 함)
USAGE_BROKEN = sys.maxsize


def _load_usage(settings: Settings, now: datetime) -> int | None:
    """오늘(UTC) 사용 수. 파일이 없거나 날짜가 지났으면 0, 깨졌거나 모양이 다르면 None(경고 로그)."""
    path = _usage_path(settings)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return 0
    except OSError as e:
        log.warning("클라우드 사용량 파일(%s)을 읽지 못해 오늘은 클라우드 대체를 쓰지 않아요: %s", USAGE_FILE, type(e).__name__)
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    count = data.get("cloudChunks") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or not isinstance(data.get("date"), str)
            or not isinstance(count, int) or isinstance(count, bool) or count < 0):
        log.warning("클라우드 사용량 파일(%s)이 깨져 오늘은 클라우드 대체를 쓰지 않아요. 확인한 뒤 고치거나 지워 주세요.",
                    USAGE_FILE)
        return None
    return count if data["date"] == _utc_date(now) else 0


def read_cloud_usage(settings: Settings, now: datetime) -> int:
    """오늘(UTC) 클라우드로 처리한 청크 수. 날짜가 바뀌었거나 파일이 없으면 0.

    파일은 있는데 깨졌거나 모양이 다르면 상한에 닿은 것으로 본다(USAGE_BROKEN, 닫힘, T-162).
    """
    count = _load_usage(settings, now)
    return USAGE_BROKEN if count is None else count


def _add_cloud_usage(settings: Settings, now: datetime, delta: int = 1) -> None:
    """사용 수를 더한다(worker_lock을 쥔 워커 한 곳에서만 쓴다). 깨진 파일은 덮어쓰지 않는다(운영자가 보도록)."""
    path = _usage_path(settings)
    current = _load_usage(settings, now)
    if current is None:
        # 깨졌으면 그날은 클라우드를 안 쓰니 불릴 일이 없다. 혹시 불려도 경고만(파일은 그대로)
        log.warning("클라우드 사용량 파일이 깨져 사용 수를 더하지 않았어요.")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    seedmeta.atomic_write_json(path, {"date": _utc_date(now), "cloudChunks": max(0, current + delta)})


# ── 워커 ────────────────────────────────────────────


def _short(e: BaseException) -> str:
    return str(e)[:ERROR_MAX_LEN] or type(e).__name__


class ExtractWorker:
    def __init__(self, settings: Settings, workspaces: Iterable[str], extractor: Extractor, insert: Inserter,
                 ollama_url: str | None = None, cloud_extractor: Extractor | None = None,
                 health_fn: Callable[[], Awaitable[bool]] | None = None, vocabulary: Iterable[str] | None = None,
                 max_attempts: int | None = None, windows: str | None = None, fallback: str | None = None,
                 daily_cap: int | None = None) -> None:
        self.settings = settings
        self.workspaces = list(workspaces)
        for ws in self.workspaces:
            seedmeta.validate_workspace(ws)
        self.extractor = extractor
        self.insert = insert
        self.cloud_extractor = cloud_extractor
        url = settings.extract_ollama_url if ollama_url is None else ollama_url
        self.ollama_url = url
        self.health_fn = health_fn or (lambda: health(url))
        if vocabulary is None:
            vocabulary = build_extraction_config(settings.common_graph())["vocabulary"]
        self.vocabulary = list(vocabulary)
        self.max_attempts = settings.extract_max_attempts if max_attempts is None else max_attempts
        self.windows = parse_windows(settings.extract_window if windows is None else windows)
        self.fallback = settings.extract_fallback if fallback is None else fallback
        self.daily_cap = settings.extract_cloud_daily_cap if daily_cap is None else daily_cap

    def _eligible(self, c: Mapping[str, Any]) -> bool:
        # pending도 시도 수 상한을 본다: 처리 중 프로세스를 죽이는 청크가 복구·재시도를 끝없이 되풀이하지 않게.
        # 낡은 청크(stale, 문서 새 판본에 없음, T-162)는 다시 추출하지 않는다(처리 중 죽어 복구된 것 포함)
        return (c.get("status") in ("pending", "failed") and not c.get("stale")
                and not is_given_up(c, self.max_attempts))

    async def run_window(self, now: datetime) -> dict[str, Any]:
        """창 한 번. 반환: {healthy, done, failed, cloud, stopped, skipped, errors(큐를 못 읽은 워크스페이스)}."""
        summary: dict[str, Any] = {"healthy": None, "done": 0, "failed": 0, "cloud": 0, "stopped": None,
                                   "skipped": None, "errors": []}
        if not in_window(now, self.windows):
            summary["skipped"] = "시간창 밖"
            return summary
        if not self.ollama_url:
            # 주소가 비면 워커 전체가 꺼짐(클라우드 대체 포함)
            summary["skipped"] = "EXTRACT_OLLAMA_URL 없음(워커 꺼짐)"
            return summary
        healthy = await self.health_fn()
        summary["healthy"] = healthy
        if healthy:
            targets, extractor, via = self.workspaces, self.extractor, "mac"
        elif self.fallback == "cloud" and self.cloud_extractor is not None:
            # 공통 워크스페이스는 늘 맥만(운영자 승인 흐름, ADR 0006)
            targets, extractor, via = [w for w in self.workspaces if not is_common(w)], self.cloud_extractor, "cloud"
        else:
            return summary
        for ws in targets:
            try:
                stop = await self._drain(ws, extractor, via, summary, now)
            except QueueError as e:
                # 큐 파일이 깨진 워크스페이스만 건너뛰고 나머지는 계속
                log.error("추출 큐 %s: 이번 창은 건너뛰어요: %s", ws, e)
                summary["errors"].append(ws)
                continue
            if stop:
                summary["stopped"] = stop
                break
        return summary

    def _pick(self, ws: str, tried: set[str], now: datetime) -> dict | None:
        """(스레드에서 부른다) 잠금 안에서 처리할 청크를 골라 running(시도 수 +1)으로 표시한다.

        반환: None(없음) | {"kind": "bad", ...}(안전하지 않은 청크, 포기로 표시함) | {"kind": "ok", "chunk", "prev"}.
        """

        def pick(chunks: list[dict]) -> tuple[bool, dict | None]:
            for c in chunks:
                key = str(c.get("id"))
                if key in tried or not self._eligible(c):
                    continue
                tried.add(key)
                attempts = int(c.get("attempts") or 0)
                if not valid_chunk_id(c.get("id")) or c.get("workspace") != ws:
                    # 큐 파일이 손대졌을 때: 결과 파일 경로를 만들지 않고 포기로 둔다
                    c.update(status="failed", attempts=max(attempts, self.max_attempts), updatedAt=_iso(now),
                             lastError="청크 id나 워크스페이스가 큐와 맞지 않아 건너뛰었어요.")
                    return True, {"kind": "bad", "id": key}
                prev = {"status": c.get("status") or "pending", "attempts": attempts}
                c.update(status="running", attempts=attempts + 1, lastError=None, updatedAt=_iso(now))
                return True, {"kind": "ok", "chunk": dict(c, workspace=ws), "prev": prev}
            return False, None

        return _mutate(self.settings, ws, pick)

    async def _drain(self, ws: str, extractor: Extractor, via: str, summary: dict, now: datetime) -> str | None:
        """ws의 처리할 청크를 하나씩 끝까지. 창을 멈춰야 하면 그 이유를 돌려준다."""
        # 이번 창에서 이미 시도한 청크는 다시 집지 않는다(파싱 실패 청크를 한 창에서 되풀이하지 않게)
        tried: set[str] = set()
        while True:
            # 큐 잠금·파일 입출력은 모두 스레드(_in_thread)로: 다른 프로세스(--enqueue 등)가 큐 잠금을 쥐어도
            # 이벤트 루프(서버의 /health·/v1/analogy)는 막히지 않는다(T-161)
            if via == "cloud" and await _in_thread(read_cloud_usage, self.settings, now) >= self.daily_cap:
                return "클라우드 하루 상한"
            picked = await _in_thread(self._pick, ws, tried, now)
            if picked is None:
                return None
            if picked["kind"] == "bad":
                summary["failed"] += 1
                log.error("추출 큐 %s: 안전하지 않은 청크 %r를 포기로 표시했어요.", ws, picked["id"])
                continue
            chunk, prev = picked["chunk"], picked["prev"]
            cid = chunk["id"]
            if via == "cloud":
                # 호출 전에 센다(실패해도 비용이 드니까). 설정 오류(4xx)면 되돌린다
                await _in_thread(_add_cloud_usage, self.settings, now)
            try:
                entities, relationships = await extractor(chunk["text"])
                entities, relationships = filter_extraction(entities, relationships, self.vocabulary)
            except ExtractConfigError as e:
                # 설정 오류: 청크는 이전 상태·시도 수 그대로 되돌리고 창을 멈춘다(상한에 닿아 포기되지 않게)
                await _in_thread(_update, self.settings, ws, cid, now, status=prev["status"],
                                        attempts=prev["attempts"], lastError=_short(e))
                if via == "cloud":
                    await _in_thread(_add_cloud_usage, self.settings, now, -1)
                log.error("추출 큐 %s: %s 설정 오류, 이번 창을 멈춰요(시도 수는 그대로): %s", ws, via, e)
                return "설정 오류"
            except ExtractConnectionError as e:
                await self._fail(ws, cid, now, _short(e), summary)
                log.warning("추출 큐 %s: 청크 %s 연결 실패, 이번 창을 멈춰요: %s", ws, cid, e)
                return "연결 끊김"
            except Exception as e:  # 파싱 실패 등: 그 청크만 실패
                await self._fail(ws, cid, now, _short(e), summary)
                log.warning("추출 큐 %s: 청크 %s 추출 실패: %s", ws, cid, e)
                continue
            try:
                await self.insert(chunk, entities, relationships)
            except (ExtractConnectionError, httpx.TransportError) as e:
                await self._fail(ws, cid, now, f"삽입 중 연결 실패: {_short(e)}", summary)
                log.warning("추출 큐 %s: 청크 %s 삽입 중 연결 실패, 이번 창을 멈춰요: %s", ws, cid, e)
                return "연결 끊김"
            except Exception as e:
                await self._fail(ws, cid, now, f"삽입 실패: {type(e).__name__}: {_short(e)}", summary)
                log.warning("추출 큐 %s: 청크 %s 삽입 실패: %s", ws, cid, e)
                continue
            await _in_thread(_update, self.settings, ws, cid, now, status="done", lastError=None, via=via)
            summary["done"] += 1
            if via == "cloud":
                summary["cloud"] += 1

    async def _fail(self, ws: str, cid: str, now: datetime, message: str, summary: dict) -> None:
        await _in_thread(_update, self.settings, ws, cid, now, status="failed",
                                lastError=message[:ERROR_MAX_LEN])
        summary["failed"] += 1


def _default_clock() -> datetime:
    # 시간창은 서버 시간대, 하루 상한은 UTC 날짜로 본다
    return datetime.now().astimezone()


async def run_forever(worker: ExtractWorker, clock: Callable[[], datetime] = _default_clock,
                      sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, interval_s: float | None = None,
                      max_iterations: int | None = None, on_start: Callable[[], None] | None = None) -> list[dict]:
    """워커 잠금을 잡고(이미 잡혀 있으면 WorkerLocked), running을 복구한 뒤 interval_s마다 창을 연다.

    창 오류는 기록만 하고 다음 주기로. 큐 파일이 깨진 워크스페이스는 그 워크스페이스만 건너뛴다.
    on_start는 잠금을 잡고 복구까지 끝낸 뒤 한 번 부른다(서버 /health의 extract.running, T-161).
    취소되면(서버 종료) 잠금을 풀고 끝난다. 처리 중이던 running 청크는 다음 시작의 복구가 되돌린다.
    """
    interval = worker.settings.extract_interval_s if interval_s is None else interval_s
    results: list[dict] = []
    # 잠금은 기다리지 않고 잡으므로 루프 안에서 바로. 복구는 큐 잠금을 기다릴 수 있어 스레드에서(T-161)
    with worker_lock(worker.settings):
        await _in_thread(recover_running, worker.settings, worker.workspaces)
        if on_start is not None:
            on_start()
        i = 0
        while max_iterations is None or i < max_iterations:
            if i:
                await sleep(interval)
            try:
                summary = await worker.run_window(clock())
            except Exception as e:  # 워커는 계속 돈다
                log.error("추출 큐 창 실패: %s", e)
                summary = {"error": _short(e)}
            results.append(summary)
            i += 1
    return results


# ── CLI ─────────────────────────────────────────────


def _default_cloud(settings: Settings, graph: Mapping[str, Any]) -> Extractor | None:
    if settings.extract_fallback != "cloud":
        return None
    if not settings.gemini_api_key:
        log.warning("EXTRACT_FALLBACK=cloud인데 GEMINI_API_KEY가 없어 클라우드 대체를 쓰지 않아요.")
        return None
    from app.llm import GeminiLLM

    # 추출은 호버보다 긴 글을 다루므로 따로 타임아웃(EXTRACT_CLOUD_TIMEOUT_S, T-162). 호버 GeminiLLM 기본값은 그대로
    llm = GeminiLLM(settings.gemini_api_key, settings.keyword_model, timeout=settings.extract_cloud_timeout_s)
    return make_cloud_extractor(llm, graph)


def build_default_worker(settings: Settings, workspaces: Iterable[str] | None = None) -> ExtractWorker:
    """설정만으로 실제 워커: 맥 Ollama 추출(EXTRACT_STEPS, 기본 2단계) + 결과 파일 삽입(T-421 전) + (설정되면) 클라우드 대체."""
    graph = settings.common_graph()
    return ExtractWorker(
        settings, list(settings.extract_workspaces if workspaces is None else workspaces),
        extractor=make_ollama_extractor(settings.extract_ollama_url, settings.extract_model, graph,
                                        steps=settings.extract_steps, tag_prompt=settings.extract_tag_prompt,
                                        step1_tags=settings.extract_step1_tags,
                                        verify_prompt=settings.extract_verify_prompt,
                                        tag_types=settings.extract_tag_types,
                                        subject_match=settings.extract_subject_match,
                                        agree=settings.extract_verify_agree),
        insert=make_result_writer(settings),
        cloud_extractor=_default_cloud(settings, graph),
        vocabulary=build_extraction_config(graph)["vocabulary"],
    )


def requeue_after_reset(chunks: list[dict], now: datetime | None = None) -> list[dict]:
    """seed --reset 뒤 되돌려 쓸 큐(T-161). 인덱스가 지워졌으니 done은 다시 추출·삽입하도록 pending(시도 0)으로.

    failed(상한 도달 포함)·pending은 그대로 둔다. running은 워커가 멈춘 뒤에만 리셋하므로 죽은 흔적이라
    그대로 두면 다음 워커 시작의 복구가 되돌린다. 낡은 청크(stale, T-162)는 지울 인덱스 항목도 함께
    없어졌으니 상태와 상관없이 뺀다.
    """
    out = []
    for c in chunks:
        if c.get("stale"):
            continue
        c = dict(c)
        if c.get("status") == "done":
            c.update(status="pending", attempts=0, lastError=None, via=None, updatedAt=_iso(now))
        out.append(c)
    return out


@contextmanager
def reset_queue_guard(settings: Settings, workspace: str) -> Iterator[list[dict]]:
    """seed --reset용(T-161): 배타 큐 잠금을 쥔 채 큐를 읽어 준다(깨졌으면 QueueError, 아무것도 안 건드림).

    블록이 예외 없이 끝나면 같은 잠금 아래에서 같은 자리에 done → pending으로 원자적으로 고쳐 쓴다.
    블록 안에서 실패하면 원래 큐 파일을 그대로 둔다. 큐·잠금 파일은 지우지 않으므로(잠금 inode 유지)
    리셋 중 들어온 --enqueue는 잠금을 기다렸다가 되살린 큐 뒤에 붙는다.
    """
    with queue_lock(settings, workspace):
        chunks = _read_queue(settings, workspace)
        yield chunks
        if chunks:
            _write_queue(settings, workspace, requeue_after_reset(chunks))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.extract_worker", description="추출 큐 워커(T-414)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="창 한 번 실행(시간창·헬스체크 포함)")
    mode.add_argument("--enqueue", metavar="FILE", help="문서를 청크로 나눠 큐에 넣기")
    mode.add_argument("--status", action="store_true", help="워크스페이스별 상태 개수")
    parser.add_argument("--workspace", action="append",
                        help="워크스페이스(여러 번 가능). 기본: --enqueue는 WORKSPACE, 나머지는 EXTRACT_WORKSPACES")
    parser.add_argument("--doc-id", help="--enqueue 문서 id(기본: file:<파일 절대 경로>, 운영은 <출처 URL>#<판본>)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    settings = Settings.from_env()
    workspaces = args.workspace or list(settings.extract_workspaces)

    if args.enqueue:
        path = Path(args.enqueue)
        text = path.read_text(encoding="utf-8")
        ws = (args.workspace or [settings.workspace])[0]
        # 기본 docId는 정규화한 절대 경로(이름만 같은 다른 폴더 파일과 겹치지 않게, T-162)
        doc_id = args.doc_id or f"file:{path.resolve()}"
        total = len(set(chunk_text(text)))
        try:
            r = enqueue(settings, ws, doc_id, text)
        except EmptyDocumentError as e:
            print(f"{ws}: {e}")
            return 1
        print(f"{ws}: 청크 {total}개 중 {r['added']}개를 넣었어요(이미 있던 {total - r['added']}개는 건너뜀). "
              f"새 판본에 없는 청크 {r['removed']}개를 뺐고 {r['stale']}개는 낡음(stale)으로 표시했어요.")
        return 0

    if args.status:
        for ws in workspaces:
            try:
                c = status_counts(settings, ws, settings.extract_max_attempts)
            except QueueError as e:
                print(f"{ws}: {e}")
                continue
            print(f"{ws}: pending {c['pending']}, running {c['running']}, done {c['done']}, "
                  f"failed {c['failed']}(포기 {c['gaveUp']}), 합계 {c['total']}")
        return 0

    # --once
    if not settings.extract_ollama_url:
        print("EXTRACT_OLLAMA_URL이 비어 있어 맥 추출이 꺼져 있어요.")
    worker = build_default_worker(settings, workspaces)
    try:
        with worker_lock(settings):
            recover_running(settings, workspaces)
            s = asyncio.run(worker.run_window(_default_clock()))
    except WorkerLocked as e:
        print(str(e))
        return 1
    if s["skipped"]:
        print(f"건너뜀: {s['skipped']}")
    else:
        print(f"맥 응답 {'있음' if s['healthy'] else '없음'}: 완료 {s['done']}(클라우드 {s['cloud']}), "
              f"실패 {s['failed']}" + (f", 멈춤: {s['stopped']}" if s["stopped"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
