"""추출 큐 워커(T-414) 테스트.

가짜 Ollama는 127.0.0.1의 실제 소켓 서버(ThreadingHTTPServer)다. 켰다 끄고 같은 포트로 다시 켜서
맥이 꺼졌다 켜지는 상황을 그대로 만든다. 밖으로 나가는 네트워크는 없다.
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app import extract_worker as ew
from app.extract import TAG_LINK_MARK, TAG_VERIFY_MARK
from app.config import Settings, load_common_graph
from app.seedmeta import WorkspaceError

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMON_GRAPH = REPO_ROOT / "extension" / "data" / "common" / "maplestory.json"
# 시간창 안(02:00 UTC)과 밖(12:00 UTC)
IN_WINDOW = datetime(2026, 11, 10, 2, 0, tzinfo=timezone.utc)
OUT_WINDOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
USER_WS = "u_tester"
COMMON_WS = "common_maplestory"


# ── 가짜 Ollama(실제 소켓) ─────────────────────────────


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fake_tag_reply(fake: "FakeOllama", user: str) -> str:
    """2단계 기본 답: 확률형 강화(0.9, 근거 = 청크 앞 12자) + 단계별 비용 증가(0.4, 낮은 확신) + 목록 밖 라벨.
    subject는 물은 개념 이름(운영 기본 v2 프롬프트가 subject를 확인한다, T-236)."""
    text = user.split("[입력]\n", 1)[1].split("\n\n[개념]", 1)[0]
    concept = user.split("[개념] ", 1)[1].split("\n", 1)[0]
    if fake.tag_content is not None:
        return fake.tag_content(text, concept)
    ev = text[:12]
    name = concept.split(" (", 1)[0]
    return json.dumps({"tags": [
        {"label": "확률형 강화", "confidence": 0.9, "evidence": ev, "subject": name},
        {"label": "단계별 비용 증가", "confidence": 0.4, "evidence": ev, "subject": name},
        {"label": "목록밖구조", "confidence": 0.95, "evidence": ev, "subject": name},
    ]}, ensure_ascii=False)


def fake_verify_reply(fake: "FakeOllama", user: str) -> str:
    """1단계 태그 관계 확인 기본 답(T-238): ok, 확신 0.9, 근거 = 청크 앞 12자, subject = 물은 개념."""
    text = user.split("[입력]\n", 1)[1].split("\n\n[개념]", 1)[0]
    concept = user.split("[개념] ", 1)[1].split("\n", 1)[0]
    label = user.split("[구조] ", 1)[1].split(":", 1)[0].split("\n", 1)[0]
    if fake.verify_content is not None:
        return fake.verify_content(text, concept, label)
    return json.dumps({"ok": True, "confidence": 0.9, "evidence": text[:12], "subject": concept}, ensure_ascii=False)


class FakeOllama:
    """/api/tags 와 /api/chat 만 흉내 낸다.

    - 사용자 글에 "깨진응답"이 있으면 JSON이 아닌 content(파싱 실패)
    - die_on_call=N 이면 N번째 /api/chat 요청에서 답 없이 연결을 끊고 서버를 내린다(처리 중 맥이 꺼짐)
    """

    def __init__(self, port: int | None = None) -> None:
        self.port = port or _free_port()
        self.chat_calls: list[dict] = []
        self.die_on_call: int | None = None
        # 0이 아니면 /api/chat이 이 상태 코드로 답한다(설정 오류 흉내, 예 404 모델 없음)
        self.chat_status = 0
        # 0보다 크면 /api/chat이 이만큼(초) 늦게 답한다(청크 중간 타임아웃 흉내)
        self.delay_s = 0.0
        # True면 MLX 러너처럼 format이 있는 요청에 501 "structured output is unavailable"(T-413)
        self.no_structured_output = False
        # True면 정상 응답을 코드 펜스와 앞 설명으로 감싼다(JSON 모드 없이 답하는 모델 흉내)
        self.fenced = False
        # 2단계 태그 연결 요청(system이 TAG_LINK_MARK로 시작, T-233)의 답을 바꾸려면 (청크 글, 개념 줄) → content
        self.tag_content = None
        # 1단계 태그 관계 확인 요청(system이 TAG_VERIFY_MARK로 시작, T-238)의 답을 바꾸려면 (청크 글, 개념, 라벨) → content
        self.verify_content = None
        # dict면 1단계 추출 요청에 이 {"entities", "relationships"}로 답한다(기본은 아래 스타포스 강화 응답)
        self.extraction = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._stopper: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def running(self) -> bool:
        self._join_stopper()
        return self._server is not None

    def _join_stopper(self) -> None:
        if self._stopper is not None:
            self._stopper.join(timeout=5)
            self._stopper = None

    def stop_in_background(self) -> None:
        """요청 처리 스레드에서 부른다. 서버는 바로 '꺼짐'으로 보고, 실제 종료는 다른 스레드에서."""
        server, self._server = self._server, None
        if server is not None:
            self._stopper = threading.Thread(target=lambda: (server.shutdown(), server.server_close()), daemon=True)
            self._stopper.start()

    def start(self) -> None:
        self._join_stopper()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # 테스트 출력 조용히
                pass

            def _json(self, status: int, body: dict) -> None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/api/tags":
                    self._json(200, {"models": [{"name": "gemma4:12b"}]})
                else:
                    self._json(404, {"error": "없음"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path != "/api/chat":
                    self._json(404, {"error": "없음"})
                    return
                fake.chat_calls.append(body)
                if fake.die_on_call is not None and len(fake.chat_calls) >= fake.die_on_call:
                    fake.die_on_call = None
                    # 답 없이 연결을 끊고, 서버도 내린다(다른 스레드에서)
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    fake.stop_in_background()
                    return
                if fake.delay_s:
                    import time as _time
                    _time.sleep(fake.delay_s)
                if fake.chat_status:
                    self._json(fake.chat_status, {"error": f"model '{body.get('model')}' not found"})
                    return
                if fake.no_structured_output and "format" in body:
                    self._json(501, {"error": "structured output is unavailable"})
                    return
                user = body["messages"][-1]["content"]
                if body["messages"][0]["content"].startswith(TAG_VERIFY_MARK):
                    content = fake_verify_reply(fake, user)
                    self._json(200, {"model": body.get("model"), "message": {"role": "assistant", "content": content},
                                     "done": True, "prompt_eval_count": 900, "eval_count": 30})
                    return
                if body["messages"][0]["content"].startswith(TAG_LINK_MARK):
                    content = fake_tag_reply(fake, user)
                    self._json(200, {"model": body.get("model"), "message": {"role": "assistant", "content": content},
                                     "done": True, "prompt_eval_count": 900, "eval_count": 40})
                    return
                if "깨진응답" in user:
                    content = "죄송해요, 지금은 못 해요."
                elif fake.extraction is not None:
                    content = json.dumps(fake.extraction, ensure_ascii=False)
                else:
                    content = json.dumps({
                        "entities": [
                            {"name": "스타포스 강화", "type": "게임시스템", "description": "장비 강화 시스템이다."},
                            {"name": "확률형 강화", "type": "추상구조", "description": "확률로 강화되는 구조다."},
                            {"name": "목록밖구조", "type": "추상구조", "description": "통제 어휘 밖이다."},
                        ],
                        "relationships": [
                            {"source": "스타포스 강화", "target": "확률형 강화", "keywords": "확률", "description": "확률로 강화된다."},
                            {"source": "스타포스 강화", "target": "목록밖구조", "keywords": "x", "description": "버려질 관계."},
                        ],
                    }, ensure_ascii=False)
                    if fake.fenced:
                        content = f"다음은 추출 결과예요.\n```json\n{content}\n```\n끝."
                try:
                    self._json(200, {"model": body.get("model"), "message": {"role": "assistant", "content": content},
                                     "done": True})
                except OSError:  # 클라이언트가 타임아웃으로 먼저 끊음
                    pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02},
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._join_stopper()
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()


@pytest.fixture
def ollama():
    fake = FakeOllama()
    fake.start()
    yield fake
    fake.stop()


# ── 공용 ─────────────────────────────────────────────


def make_settings(tmp_path: Path, **env: str) -> Settings:
    base = {"LIGHTRAG_WORKING_DIR": str(tmp_path / "rag"), "COMMON_GRAPH_PATH": str(COMMON_GRAPH),
            "EMBEDDING_PROVIDER": "hash", "EXTRACT_WINDOW": "01:00-07:00"}
    base.update(env)
    return Settings.from_env(base)


class Inserted:
    """가짜 LightRAG 삽입 콜백. 같은 청크가 두 번 들어오는지 본다."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list, list]] = []

    async def __call__(self, chunk: dict, entities: list, relationships: list) -> None:
        self.calls.append((chunk["id"], entities, relationships))

    def ids(self) -> list[str]:
        return [c[0] for c in self.calls]


def make_worker(settings: Settings, url: str, insert: Inserted, workspaces=(COMMON_WS,), steps: str = "one",
                **kw) -> ew.ExtractWorker:
    """큐 동작 테스트용 워커. 호출 수를 세는 테스트가 많아 기본은 한 번 추출(steps="one"),
    2단계(운영 기본, T-233)는 steps="two"로 따로 시험한다."""
    graph = load_common_graph(COMMON_GRAPH)
    return ew.ExtractWorker(settings, list(workspaces),
                            extractor=ew.make_ollama_extractor(url, "gemma4:12b", graph, steps=steps),
                            insert=insert, ollama_url=url, **kw)


def statuses(settings: Settings, ws: str = COMMON_WS) -> list[str]:
    return [c["status"] for c in ew.load_queue(settings, ws)]


def enqueue_n(settings: Settings, ws: str, n: int, prefix: str = "문단") -> None:
    for i in range(n):
        ew.enqueue(settings, ws, f"doc-{prefix}-{i}", f"{prefix} {i}: 스타포스 강화는 확률로 별을 붙인다.")


# ── 청크 나누기·큐 파일 ───────────────────────────────


def test_chunk_text_packs_paragraphs_with_overlap():
    paras = [("가" * 500) for _ in range(5)]
    chunks = ew.chunk_text("\n\n".join(paras), size=1200, overlap=100)
    assert len(chunks) >= 2
    assert all(len(c) <= 1200 for c in chunks)
    # 다음 청크는 앞 청크 끝 100자로 시작한다
    assert chunks[1].startswith(chunks[0][-100:])


def test_chunk_text_splits_long_paragraph_and_skips_blank():
    chunks = ew.chunk_text("나" * 3000 + "\n\n\n   \n\n" + "다" * 10, size=1200, overlap=100)
    assert all(0 < len(c) <= 1200 for c in chunks)
    assert "".join(chunks).count("다") == 10
    assert ew.chunk_text("  \n\n ") == []


def test_enqueue_writes_pending_chunks_and_is_idempotent(tmp_path):
    s = make_settings(tmp_path)
    added = ew.enqueue(s, COMMON_WS, "guide-1", "첫 문단이에요.\n\n둘째 문단이에요.")
    assert added == {"added": 1, "removed": 0, "stale": 0}
    again = ew.enqueue(s, COMMON_WS, "guide-1", "첫 문단이에요.\n\n둘째 문단이에요.")
    assert again == {"added": 0, "removed": 0, "stale": 0}  # 같은 문서·같은 청크는 다시 넣지 않는다
    q = ew.load_queue(s, COMMON_WS)
    assert len(q) == 1
    c = q[0]
    assert c["status"] == "pending" and c["attempts"] == 0 and c["docId"] == "guide-1"
    assert c["workspace"] == COMMON_WS and c["lastError"] is None and c["updatedAt"]
    path = tmp_path / "rag" / COMMON_WS / ew.QUEUE_FILE
    assert path.is_file()


def test_queue_write_is_atomic_and_leaves_no_temp_files(tmp_path, monkeypatch):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "d1", "하나")
    before = (tmp_path / "rag" / COMMON_WS / ew.QUEUE_FILE).read_text("utf-8")

    def boom(*a, **k):
        raise OSError("디스크 가득")

    monkeypatch.setattr(ew.seedmeta.os, "replace", boom)
    with pytest.raises(OSError):
        ew.enqueue(s, COMMON_WS, "d2", "둘")
    monkeypatch.undo()
    assert (tmp_path / "rag" / COMMON_WS / ew.QUEUE_FILE).read_text("utf-8") == before
    # 임시 파일은 남지 않는다(잠금 파일만 옆에 있다)
    assert sorted(p.name for p in (tmp_path / "rag" / COMMON_WS).iterdir()) == [ew.QUEUE_FILE, ew.QUEUE_LOCK_FILE]


@pytest.mark.parametrize("bad", ["../escape", "a/b", ".", "", "with space"])
def test_queue_rejects_unsafe_workspace(tmp_path, bad):
    s = make_settings(tmp_path)
    with pytest.raises(WorkspaceError):
        ew.enqueue(s, bad, "d", "글")


def test_queue_rejects_symlinked_workspace(tmp_path):
    s = make_settings(tmp_path)
    (tmp_path / "rag").mkdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "rag" / "u_link").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(WorkspaceError):
        ew.enqueue(s, "u_link", "d", "글")


def test_broken_queue_file_raises_instead_of_wiping(tmp_path):
    s = make_settings(tmp_path)
    d = tmp_path / "rag" / COMMON_WS
    d.mkdir(parents=True)
    (d / ew.QUEUE_FILE).write_text("{깨짐", "utf-8")
    with pytest.raises(ew.QueueError):
        ew.load_queue(s, COMMON_WS)


# ── 시간창 ───────────────────────────────────────────


def test_window_parsing_and_wrap_past_midnight():
    w = ew.parse_windows("12:10-13:00, 23:00-07:00")
    assert ew.in_window(datetime(2026, 1, 1, 12, 30), w)
    assert ew.in_window(datetime(2026, 1, 1, 23, 30), w)
    assert ew.in_window(datetime(2026, 1, 1, 3, 0), w)
    assert not ew.in_window(datetime(2026, 1, 1, 8, 0), w)
    assert ew.in_window(datetime(2026, 1, 1, 8, 0), ew.parse_windows(""))  # 비우면 늘 열림
    with pytest.raises(ValueError):
        ew.parse_windows("25:00-01:00")


# ── 헬스체크 ─────────────────────────────────────────


def test_health_true_when_up_false_when_down(ollama):
    assert asyncio.run(ew.health(ollama.url)) is True
    ollama.stop()
    assert asyncio.run(ew.health(ollama.url)) is False
    assert asyncio.run(ew.health("")) is False  # 주소가 비면 워커 꺼짐


# ── 창 실행: 켜짐 → 완료 ──────────────────────────────


def test_window_processes_chunks_one_by_one_and_filters_vocabulary(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 3)
    ins = Inserted()
    summary = asyncio.run(make_worker(s, ollama.url, ins).run_window(IN_WINDOW))
    assert summary["healthy"] is True and summary["done"] == 3
    assert statuses(s) == ["done", "done", "done"]
    assert len(ollama.chat_calls) == 3
    # 요청 모양: 스트리밍 끔, JSON 모드, 모델, 컨텍스트
    req = ollama.chat_calls[0]
    assert req["stream"] is False and req["format"] == "json" and req["model"] == "gemma4:12b"
    assert req["options"]["num_ctx"] == 16384
    assert "확률형 강화" in req["messages"][0]["content"]  # 통제 어휘가 system에(규칙 9)
    # 삽입은 청크마다 한 번, 목록 밖 추상구조와 그 관계는 버려진다
    assert len(ins.calls) == 3
    _, ents, rels = ins.calls[0]
    assert [e["name"] for e in ents] == ["스타포스 강화", "확률형 강화"]
    assert [r["target"] for r in rels] == ["확률형 강화"]


def test_parse_failure_marks_failed_and_continues(tmp_path, ollama):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "a", "깨진응답 문단")
    ew.enqueue(s, COMMON_WS, "b", "정상 문단")
    ins = Inserted()
    summary = asyncio.run(make_worker(s, ollama.url, ins).run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert [c["status"] for c in q] == ["failed", "done"]
    assert q[0]["attempts"] == 1 and "JSON" in q[0]["lastError"]
    assert summary["failed"] == 1 and summary["done"] == 1
    assert len(ins.calls) == 1


def test_no_structured_output_retries_without_format_then_keeps_off(tmp_path, ollama):
    """MLX 러너는 format에 501로 답한다(T-413). 한 번 format 없이 다시 보내고, 그 뒤 청크는 처음부터 없이."""
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)
    ollama.no_structured_output = True
    ollama.fenced = True
    ins = Inserted()
    summary = asyncio.run(make_worker(s, ollama.url, ins).run_window(IN_WINDOW))
    assert summary["done"] == 2 and summary["stopped"] is None
    assert ["format" in c for c in ollama.chat_calls] == [True, False, False]
    _, ents, _ = ins.calls[0]
    assert [e["name"] for e in ents] == ["스타포스 강화", "확률형 강화"]  # 펜스 안 JSON을 읽고 후처리까지


def test_chat_reports_json_mode(ollama):
    """A/B 하네스가 줄마다 JSON 모드였는지 적는다(T-209): 501을 받기 전엔 True, 받은 뒤엔 False."""
    chat = ew.make_ollama_chat(ollama.url, "gemma4:12b", "system")
    asyncio.run(chat("글"))
    assert chat.json_mode() is True
    ollama.no_structured_output = True
    ollama.fenced = True
    asyncio.run(chat("글"))
    assert chat.json_mode() is False


def test_other_501_is_still_connection_error(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 1)
    ollama.chat_status = 501
    summary = asyncio.run(make_worker(s, ollama.url, Inserted()).run_window(IN_WINDOW))
    assert summary["stopped"] == "연결 끊김" and len(ollama.chat_calls) == 1


@pytest.mark.parametrize("content", [
    '{"entities": [{"name": "메소"}], "relationships": []}',
    '```json\n{"entities": [{"name": "메소"}], "relationships": []}\n```',
    '결과예요.\n```json\n{"entities": [{"name": "메소"}], "relationships": []}\n```\n끝.',
    '결과: {"entities": [{"name": "메소"}], "relationships": []} 이상이에요.',
])
def test_parse_extraction_tolerates_fence_and_surrounding_text(content):
    ents, rels = ew.parse_extraction(content)
    assert ents == [{"name": "메소"}] and rels == []


@pytest.mark.parametrize("content", ["", "죄송해요.", "[1, 2]", '```json\n[1]\n```', '{"entities": "x"}'])
def test_parse_extraction_rejects_non_object(content):
    with pytest.raises(ew.ExtractParseError):
        ew.parse_extraction(content)


def test_outside_window_does_nothing(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)
    ins = Inserted()
    summary = asyncio.run(make_worker(s, ollama.url, ins).run_window(OUT_WINDOW))
    assert summary["skipped"] == "시간창 밖"
    assert statuses(s) == ["pending", "pending"]
    assert ollama.chat_calls == []


def test_unhealthy_does_nothing_without_fallback(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)
    ollama.stop()
    summary = asyncio.run(make_worker(s, ollama.url, Inserted()).run_window(IN_WINDOW))
    assert summary["healthy"] is False and summary["done"] == 0
    assert statuses(s) == ["pending", "pending"]


# ── 처리 중 끔 → 실패·창 중단 → 다시 켬 → 재개 ─────────────


def test_mac_off_mid_window_then_resume_next_window(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 4)
    ins = Inserted()
    worker = make_worker(s, ollama.url, ins)
    ollama.die_on_call = 2  # 두 번째 청크 처리 중 맥이 꺼진다

    first = asyncio.run(worker.run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert [c["status"] for c in q] == ["done", "failed", "pending", "pending"]
    assert q[1]["attempts"] == 1 and "연결" in q[1]["lastError"]
    assert first["stopped"]  # 이번 창은 중단
    assert not ollama.running
    assert ins.ids() == [q[0]["id"]]

    # 맥이 꺼진 동안의 창: 아무것도 안 함
    asyncio.run(worker.run_window(IN_WINDOW))
    assert statuses(s) == ["done", "failed", "pending", "pending"]

    # 다시 켬(같은 포트) → 다음 창에서 실패 청크 재시도 + 나머지 완료
    ollama.start()
    second = asyncio.run(worker.run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert [c["status"] for c in q] == ["done", "done", "done", "done"]
    assert q[1]["attempts"] == 2 and second["done"] == 3
    # 잃은 청크도, 두 번 들어간 청크도 없다
    assert sorted(ins.ids()) == sorted(c["id"] for c in q)
    assert len(ins.ids()) == len(set(ins.ids()))


def test_attempts_cap_gives_up(tmp_path, ollama):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "a", "깨진응답 문단")
    worker = make_worker(s, ollama.url, Inserted(), max_attempts=2)
    for _ in range(4):
        asyncio.run(worker.run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert q[0]["status"] == "failed" and q[0]["attempts"] == 2
    assert len(ollama.chat_calls) == 2
    counts = ew.status_counts(s, COMMON_WS, max_attempts=2)
    assert counts["gaveUp"] == 1 and counts["failed"] == 1


def test_ollama_4xx_is_config_error_and_does_not_use_attempts(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)
    ollama.chat_status = 404  # 모델 이름이 틀림
    worker = make_worker(s, ollama.url, Inserted(), max_attempts=2)
    for _ in range(4):
        summary = asyncio.run(worker.run_window(IN_WINDOW))
        assert summary["stopped"]  # 창은 멈춘다
    q = ew.load_queue(s, COMMON_WS)
    assert [c["status"] for c in q] == ["pending", "pending"]
    assert [c["attempts"] for c in q] == [0, 0]
    assert "설정" in q[0]["lastError"] and "404" in q[0]["lastError"]
    assert ew.status_counts(s, COMMON_WS, max_attempts=2)["gaveUp"] == 0
    assert len(ollama.chat_calls) == 4  # 창마다 앞 청크 한 번만 시도

    ollama.chat_status = 0  # 설정을 고침
    asyncio.run(worker.run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert [c["status"] for c in q] == ["done", "done"]
    assert [c["attempts"] for c in q] == [1, 1]


def test_ollama_4xx_keeps_previous_failed_status(tmp_path, ollama):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "a", "깨진응답 문단")
    worker = make_worker(s, ollama.url, Inserted())
    asyncio.run(worker.run_window(IN_WINDOW))  # 파싱 실패로 attempts 1
    ollama.chat_status = 400
    asyncio.run(worker.run_window(IN_WINDOW))
    c = ew.load_queue(s, COMMON_WS)[0]
    assert c["status"] == "failed" and c["attempts"] == 1 and "400" in c["lastError"]


def test_ollama_5xx_still_uses_attempt(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 1)
    ollama.chat_status = 500
    summary = asyncio.run(make_worker(s, ollama.url, Inserted()).run_window(IN_WINDOW))
    c = ew.load_queue(s, COMMON_WS)[0]
    assert summary["stopped"] and c["status"] == "failed" and c["attempts"] == 1


def test_insert_error_marks_failed_not_done(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)

    async def bad_insert(chunk, entities, relationships):
        raise RuntimeError("삽입 실패")

    asyncio.run(make_worker(s, ollama.url, bad_insert).run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert [c["status"] for c in q] == ["failed", "failed"]
    assert "삽입" in q[0]["lastError"]


# ── 시작 시 running 복구 ───────────────────────────────


def test_recover_running_on_start(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)
    # 프로세스가 처리 중 죽은 상태를 흉내
    q = ew.load_queue(s, COMMON_WS)
    q[0]["status"] = "running"
    ew.save_queue(s, COMMON_WS, q)
    worker = make_worker(s, ollama.url, Inserted())
    # 시작 시 복구: running → pending
    assert ew.recover_running(s, [COMMON_WS]) == 1
    assert statuses(s) == ["pending", "pending"]
    asyncio.run(worker.run_window(IN_WINDOW))
    assert statuses(s) == ["done", "done"]


def test_running_chunk_is_not_picked_by_window(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 1)
    q = ew.load_queue(s, COMMON_WS)
    q[0]["status"] = "running"
    ew.save_queue(s, COMMON_WS, q)
    asyncio.run(make_worker(s, ollama.url, Inserted()).run_window(IN_WINDOW))
    assert statuses(s) == ["running"]


# ── 클라우드 대체 ─────────────────────────────────────


class FakeCloud:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def __call__(self, text: str):
        self.texts.append(text)
        return ([{"name": "확률형 강화", "type": "추상구조", "description": "구름"}], [])


def test_cloud_fallback_only_user_workspaces_and_daily_cap(tmp_path, ollama):
    s = make_settings(tmp_path, EXTRACT_FALLBACK="cloud", EXTRACT_CLOUD_DAILY_CAP="2")
    enqueue_n(s, COMMON_WS, 2, "공통")
    enqueue_n(s, USER_WS, 3, "내문서")
    ollama.stop()  # 맥 꺼짐
    cloud = FakeCloud()
    ins = Inserted()
    worker = make_worker(s, ollama.url, ins, workspaces=(COMMON_WS, USER_WS), cloud_extractor=cloud)
    summary = asyncio.run(worker.run_window(IN_WINDOW))
    assert summary["cloud"] == 2
    assert statuses(s, COMMON_WS) == ["pending", "pending"]  # 공통은 늘 맥만
    assert statuses(s, USER_WS) == ["done", "done", "pending"]  # 하루 상한 2
    assert all("공통" not in t for t in cloud.texts)
    usage = json.loads((tmp_path / "rag" / ew.USAGE_FILE).read_text("utf-8"))
    assert usage == {"date": "2026-11-10", "cloudChunks": 2}
    assert ew.load_queue(s, USER_WS)[0]["via"] == "cloud"

    # 같은 날 다음 창: 상한이라 더 안 함
    asyncio.run(worker.run_window(IN_WINDOW))
    assert statuses(s, USER_WS) == ["done", "done", "pending"]
    # 다음 날(UTC): 다시 쓸 수 있다
    asyncio.run(worker.run_window(datetime(2026, 11, 11, 2, 0, tzinfo=timezone.utc)))
    assert statuses(s, USER_WS) == ["done", "done", "done"]
    assert len(cloud.texts) == 3


def test_cloud_not_used_when_flag_none_or_mac_up(tmp_path, ollama):
    s = make_settings(tmp_path)  # 기본 EXTRACT_FALLBACK=none
    enqueue_n(s, USER_WS, 1)
    ollama.stop()
    cloud = FakeCloud()
    asyncio.run(make_worker(s, ollama.url, Inserted(), workspaces=(USER_WS,), cloud_extractor=cloud)
                .run_window(IN_WINDOW))
    assert cloud.texts == [] and statuses(s, USER_WS) == ["pending"]

    s2 = make_settings(tmp_path / "b", EXTRACT_FALLBACK="cloud")
    enqueue_n(s2, USER_WS, 1)
    ollama.start()
    asyncio.run(make_worker(s2, ollama.url, Inserted(), workspaces=(USER_WS,), cloud_extractor=cloud)
                .run_window(IN_WINDOW))
    assert cloud.texts == [] and ew.load_queue(s2, USER_WS)[0]["via"] == "mac"


def test_settings_reject_unknown_fallback(tmp_path):
    with pytest.raises(ValueError):
        make_settings(tmp_path, EXTRACT_FALLBACK="gpu")


def test_settings_defaults(tmp_path):
    s = Settings.from_env({"COMMON_GRAPH_PATH": str(COMMON_GRAPH)})
    assert s.extract_ollama_url == ""  # 비어 있으면 워커 꺼짐
    assert s.extract_fallback == "none" and s.extract_cloud_daily_cap == 50
    assert s.extract_interval_s == 300 and s.extract_max_attempts == 5
    assert s.extract_window == "" and s.extract_workspaces == (s.workspace,)


# ── 주기 루프 ────────────────────────────────────────


def test_run_forever_calls_window_each_interval(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 1)
    worker = make_worker(s, ollama.url, Inserted())
    times = iter([OUT_WINDOW, IN_WINDOW, IN_WINDOW])
    slept: list[float] = []

    async def fake_sleep(sec: float) -> None:
        slept.append(sec)

    results = asyncio.run(ew.run_forever(worker, clock=lambda: next(times), sleep=fake_sleep,
                                         interval_s=300, max_iterations=3))
    assert [r.get("skipped") for r in results][0] == "시간창 밖"
    assert results[1]["done"] == 1
    assert slept == [300, 300]
    assert statuses(s) == ["done"]


# ── CLI ─────────────────────────────────────────────


def test_cli_enqueue_status_once(tmp_path, ollama, capsys, monkeypatch):
    env = {"LIGHTRAG_WORKING_DIR": str(tmp_path / "rag"), "COMMON_GRAPH_PATH": str(COMMON_GRAPH),
           "EXTRACT_OLLAMA_URL": ollama.url, "EXTRACT_WINDOW": ""}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    doc = tmp_path / "guide.txt"
    doc.write_text("스타포스 강화 문단이에요.\n\n" + "큐브 문단이에요. " * 200, "utf-8")

    assert ew.main(["--enqueue", str(doc)]) == 0
    out = capsys.readouterr().out
    assert "청크" in out

    assert ew.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "pending" in out and COMMON_WS in out

    assert ew.main(["--once"]) == 0
    capsys.readouterr()
    q = ew.load_queue(Settings.from_env(), COMMON_WS)
    assert q and all(c["status"] == "done" for c in q)
    # 기본 삽입(T-421 전): 추출 결과를 워크스페이스 폴더에 청크별 파일로 남긴다
    results = tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR
    assert sorted(p.stem for p in results.iterdir()) == sorted(ew.result_name(c["id"]) for c in q)


# ── 수정 2회차(리뷰) ─────────────────────────────────


def _corrupt(tmp_path: Path, ws: str) -> None:
    d = tmp_path / "rag" / ws
    d.mkdir(parents=True, exist_ok=True)
    (d / ew.QUEUE_FILE).write_text("{깨짐", "utf-8")


def test_broken_queue_only_stops_its_own_workspace(tmp_path, ollama):
    s = make_settings(tmp_path)
    _corrupt(tmp_path, COMMON_WS)
    enqueue_n(s, USER_WS, 2)
    worker = make_worker(s, ollama.url, Inserted(), workspaces=(COMMON_WS, USER_WS))
    assert ew.recover_running(s, [COMMON_WS, USER_WS]) == 0  # 깨진 쪽은 건너뛰고 죽지 않는다
    results = asyncio.run(ew.run_forever(worker, clock=lambda: IN_WINDOW, interval_s=0, max_iterations=1))
    assert results[0]["done"] == 2 and COMMON_WS in results[0]["errors"]
    assert statuses(s, USER_WS) == ["done", "done"]
    # 깨진 파일은 그대로(비우지 않음)
    assert (tmp_path / "rag" / COMMON_WS / ew.QUEUE_FILE).read_text("utf-8") == "{깨짐"


def test_cli_status_survives_broken_queue(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("LIGHTRAG_WORKING_DIR", str(tmp_path / "rag"))
    monkeypatch.setenv("COMMON_GRAPH_PATH", str(COMMON_GRAPH))
    monkeypatch.setenv("EXTRACT_WORKSPACES", f"{COMMON_WS},{USER_WS}")
    _corrupt(tmp_path, COMMON_WS)
    ew.enqueue(Settings.from_env(), USER_WS, "d", "글")
    assert ew.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "읽지 못했어요" in out and f"{USER_WS}: pending 1" in out


def test_worker_lock_refuses_second_worker(tmp_path, ollama, capsys, monkeypatch):
    s = make_settings(tmp_path)
    with ew.worker_lock(s):
        with pytest.raises(ew.WorkerLocked):
            with ew.worker_lock(s):
                pass
        worker = make_worker(s, ollama.url, Inserted())
        with pytest.raises(ew.WorkerLocked):
            asyncio.run(ew.run_forever(worker, clock=lambda: IN_WINDOW, max_iterations=1))
        for k, v in {"LIGHTRAG_WORKING_DIR": str(tmp_path / "rag"), "COMMON_GRAPH_PATH": str(COMMON_GRAPH),
                     "EXTRACT_OLLAMA_URL": ollama.url}.items():
            monkeypatch.setenv(k, v)
        assert ew.main(["--once"]) != 0
        assert "이미" in capsys.readouterr().out
    # 풀리면 다시 잡을 수 있다
    with ew.worker_lock(s):
        pass


def test_enqueue_waits_for_queue_lock_and_loses_nothing(tmp_path):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "first", "첫 글")
    done = threading.Event()

    def other():
        ew.enqueue(s, COMMON_WS, "second", "둘째 글")
        done.set()

    with ew.queue_lock(s, COMMON_WS):
        t = threading.Thread(target=other)
        t.start()
        assert not done.wait(0.3)  # 잠금을 쥔 동안 기다린다
        # 잠금 안에서 읽고-고치고-쓰기(워커가 청크 상태를 바꾸는 것과 같음)
        q = ew._read_queue(s, COMMON_WS)
        q[0]["status"] = "done"
        ew._write_queue(s, COMMON_WS, q)
    t.join(5)
    assert done.is_set()
    q = ew.load_queue(s, COMMON_WS)
    assert [c["docId"] for c in q] == ["first", "second"]
    assert q[0]["status"] == "done"  # 워커 변경도 남는다


def test_concurrent_enqueue_during_window_loses_no_chunks(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 15, "먼저")
    worker = make_worker(s, ollama.url, Inserted())

    def adder():
        for i in range(15):
            ew.enqueue(s, COMMON_WS, f"later-{i}", f"나중 {i}: 스타포스 강화")

    t = threading.Thread(target=adder)
    t.start()
    asyncio.run(worker.run_window(IN_WINDOW))
    t.join(10)
    q = ew.load_queue(s, COMMON_WS)
    assert len(q) == 30 and len({c["id"] for c in q}) == 30
    assert {c["docId"] for c in q} >= {f"later-{i}" for i in range(15)}


def test_empty_ollama_url_means_worker_off_even_with_cloud(tmp_path):
    s = make_settings(tmp_path, EXTRACT_FALLBACK="cloud")
    enqueue_n(s, USER_WS, 1)
    cloud = FakeCloud()
    worker = make_worker(s, "", Inserted(), workspaces=(USER_WS,), cloud_extractor=cloud)
    summary = asyncio.run(worker.run_window(IN_WINDOW))
    assert summary["skipped"] and cloud.texts == []
    assert statuses(s, USER_WS) == ["pending"]


def test_pending_at_attempt_cap_is_given_up_after_crash_loop(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 1)
    q = ew.load_queue(s, COMMON_WS)
    q[0].update(status="running", attempts=2)  # 처리 중 프로세스가 죽기를 되풀이
    ew.save_queue(s, COMMON_WS, q)
    assert ew.recover_running(s, [COMMON_WS]) == 1
    c = ew.load_queue(s, COMMON_WS)[0]
    assert c["status"] == "pending" and c["attempts"] == 2  # 시도 수는 그대로
    asyncio.run(make_worker(s, ollama.url, Inserted(), max_attempts=2).run_window(IN_WINDOW))
    assert ollama.chat_calls == [] and statuses(s) == ["pending"]
    assert ew.status_counts(s, COMMON_WS, max_attempts=2)["gaveUp"] == 1


@pytest.mark.parametrize("field,value", [("id", "../../escape"), ("id", "a/b"), ("workspace", USER_WS)])
def test_unsafe_chunk_is_failed_and_skipped(tmp_path, ollama, field, value):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)
    q = ew.load_queue(s, COMMON_WS)
    q[0][field] = value
    ew.save_queue(s, COMMON_WS, q)
    ins = Inserted()
    summary = asyncio.run(make_worker(s, ollama.url, ins).run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert [c["status"] for c in q] == ["failed", "done"]
    assert summary["done"] == 1 and len(ollama.chat_calls) == 1
    assert ins.ids() == [q[1]["id"]]
    assert not (tmp_path / "escape").exists()


def test_result_writer_rejects_bad_id_and_uses_given_workspace(tmp_path):
    s = make_settings(tmp_path)
    write = ew.make_result_writer(s)
    with pytest.raises(ValueError):
        asyncio.run(write({"id": "../x", "docId": "d", "workspace": COMMON_WS}, [], []))
    good = ew.chunk_id("d", "글")
    asyncio.run(write({"id": good, "docId": "d", "workspace": COMMON_WS}, [], []))
    assert (tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR / f"{good}.json").is_file()


class CloudLLM:
    """make_cloud_extractor에 넘길 가짜 LLM. status가 있으면 LLMError."""

    def __init__(self, status: int = 0) -> None:
        self.status = status
        self.calls = 0

    async def complete(self, system, user, json):
        from app.llm import LLMError

        self.calls += 1
        if self.status:
            raise LLMError(f"Gemini {self.status}: API key not valid", status=self.status)
        return '{"entities": [{"name": "확률형 강화", "type": "추상구조", "description": "구름"}], "relationships": []}'


def test_cloud_4xx_does_not_use_attempts_or_daily_usage(tmp_path, ollama):
    s = make_settings(tmp_path, EXTRACT_FALLBACK="cloud", EXTRACT_CLOUD_DAILY_CAP="5")
    enqueue_n(s, USER_WS, 2)
    ollama.stop()
    llm = CloudLLM(status=400)
    graph = load_common_graph(COMMON_GRAPH)
    worker = make_worker(s, ollama.url, Inserted(), workspaces=(USER_WS,),
                         cloud_extractor=ew.make_cloud_extractor(llm, graph))
    for _ in range(3):
        summary = asyncio.run(worker.run_window(IN_WINDOW))
        assert summary["stopped"]
    q = ew.load_queue(s, USER_WS)
    assert [c["status"] for c in q] == ["pending", "pending"] and [c["attempts"] for c in q] == [0, 0]
    assert "설정" in q[0]["lastError"]
    assert llm.calls == 3
    assert ew.read_cloud_usage(s, IN_WINDOW) == 0
    llm.status = 0  # 키를 고침
    asyncio.run(worker.run_window(IN_WINDOW))
    assert statuses(s, USER_WS) == ["done", "done"]
    assert ew.read_cloud_usage(s, IN_WINDOW) == 2


def test_cloud_5xx_uses_attempt_and_stops(tmp_path, ollama):
    s = make_settings(tmp_path, EXTRACT_FALLBACK="cloud")
    enqueue_n(s, USER_WS, 2)
    ollama.stop()
    graph = load_common_graph(COMMON_GRAPH)
    worker = make_worker(s, ollama.url, Inserted(), workspaces=(USER_WS,),
                         cloud_extractor=ew.make_cloud_extractor(CloudLLM(status=503), graph))
    summary = asyncio.run(worker.run_window(IN_WINDOW))
    q = ew.load_queue(s, USER_WS)
    assert summary["stopped"] and [c["status"] for c in q] == ["failed", "pending"] and q[0]["attempts"] == 1


def test_timeout_mid_chunk_marks_failed_and_stops_window(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)
    ollama.delay_s = 1.0
    graph = load_common_graph(COMMON_GRAPH)
    worker = ew.ExtractWorker(s, [COMMON_WS], extractor=ew.make_ollama_extractor(ollama.url, "gemma4:12b", graph,
                                                                                 timeout=0.2),
                              insert=Inserted(), ollama_url=ollama.url)
    summary = asyncio.run(worker.run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert summary["stopped"] == "연결 끊김"
    assert [c["status"] for c in q] == ["failed", "pending"] and q[0]["attempts"] == 1
    assert "Timeout" in q[0]["lastError"]


def test_insert_connection_error_stops_window(tmp_path, ollama):
    import httpx

    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)

    async def insert(chunk, entities, relationships):
        raise httpx.ConnectError("임베딩 서버 연결 실패")

    summary = asyncio.run(make_worker(s, ollama.url, insert).run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert summary["stopped"] == "연결 끊김"
    assert [c["status"] for c in q] == ["failed", "pending"] and "삽입 중 연결" in q[0]["lastError"]
    assert len(ollama.chat_calls) == 1


# ── T-162 큐 정리(T-421 넘김 (4)·(5)) ──────────────────

LONG_A = "가" * 1000
LONG_B = "나" * 1000
LONG_C = "다" * 1000


def _doc(*paras: str) -> str:
    # 문단 하나가 청크 하나가 되게(각 1000자, 둘이 합치면 1200자를 넘는다)
    return "\n\n".join(paras)


def test_chunk_id_is_content_based_without_position():
    a = ew.chunk_id("doc", "같은 글")
    assert a == ew.chunk_id("doc", "같은 글")
    assert a != ew.chunk_id("doc", "다른 글") and a != ew.chunk_id("other", "같은 글")
    head, tail = a.split("-")
    assert len(head) == 10 and len(tail) == 16
    assert ew.valid_chunk_id(a)


def test_old_format_chunk_id_still_valid():
    # T-162 전 형식 <10>-<4자리 번호>-<10>: 이미 있는 큐 파일 호환
    assert ew.valid_chunk_id("0123456789-0003-abcdef0123")


def test_editing_front_of_doc_keeps_unchanged_chunk_ids(tmp_path):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A, LONG_B))
    before = {c["text"][-50:]: c["id"] for c in ew.load_queue(s, COMMON_WS)}
    assert len(before) == 2
    # 앞에 문단을 하나 더 넣어도 B 청크는 같은 id라 다시 넣지 않는다
    r = ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_C, LONG_A, LONG_B))
    q = ew.load_queue(s, COMMON_WS)
    ids = {c["id"] for c in q}
    assert before[LONG_B[-50:]] in ids
    # 새 청크는 C, (C 끝)+A. 옛 A 청크(pending)는 새 판본에 없어 빠진다
    assert r == {"added": 2, "removed": 1, "stale": 0} and len(q) == 3


def test_duplicate_text_in_same_doc_is_one_chunk(tmp_path, monkeypatch):
    s = make_settings(tmp_path)
    # 청크 나누기가 똑같은 글을 두 번 내도 큐에는 하나만
    monkeypatch.setattr(ew, "chunk_text", lambda text: ["같은 글", "다른 글", "같은 글"])
    r = ew.enqueue(s, COMMON_WS, "doc", "무엇이든")
    q = ew.load_queue(s, COMMON_WS)
    assert [c["text"] for c in q] == ["같은 글", "다른 글"]
    assert r == {"added": 2, "removed": 0, "stale": 0}


def test_reenqueue_removes_stale_pending_and_failed_but_keeps_done_and_running(tmp_path):
    s = make_settings(tmp_path)
    long_d, long_e = "라" * 1000, "마" * 1000
    # 청크: A, (A 끝)+B, (B 끝)+C, (C 끝)+D — 청크 끝 50자로 어느 문단인지 본다
    ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A, LONG_B, LONG_C, long_d))
    ew.enqueue(s, COMMON_WS, "other", "다른 문서 글")
    q = ew.load_queue(s, COMMON_WS)
    assert len(q) == 5
    by_end = {LONG_A[-50:]: "pending", LONG_B[-50:]: "done", LONG_C[-50:]: "running", long_d[-50:]: "failed"}
    for c in q:
        if c["docId"] == "doc":
            c["status"] = by_end[c["text"][-50:]]
    ew.save_queue(s, COMMON_WS, q)
    # 새 판본: A는 그대로(같은 id), B·C·D는 빠지고 E가 새로
    r = ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A, long_e))
    assert r == {"added": 1, "removed": 1, "stale": 2}
    q = ew.load_queue(s, COMMON_WS)
    doc = {c["text"][-50:]: c for c in q if c["docId"] == "doc"}
    # failed(D)는 빠지고, done(B)·running(C)는 남되 stale, A는 pending 그대로
    assert long_d[-50:] not in doc
    assert doc[LONG_B[-50:]]["status"] == "done" and doc[LONG_B[-50:]]["stale"] is True
    assert doc[LONG_C[-50:]]["status"] == "running" and doc[LONG_C[-50:]]["stale"] is True
    assert doc[LONG_A[-50:]]["status"] == "pending" and not doc[LONG_A[-50:]].get("stale")
    assert doc[long_e[-50:]]["status"] == "pending"
    # 다른 문서는 건드리지 않는다
    assert [c["text"] for c in q if c["docId"] == "other"] == ["다른 문서 글"]
    # 같은 판본을 다시 넣어도 아무것도 바뀌지 않는다
    assert ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A, long_e)) == {"added": 0, "removed": 0, "stale": 0}


def test_reenqueue_removes_stale_pending(tmp_path):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A, LONG_B))
    r = ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A))
    assert r == {"added": 0, "removed": 1, "stale": 0}
    assert [c["text"] for c in ew.load_queue(s, COMMON_WS)] == [LONG_A]


def test_stale_chunk_back_in_new_version_is_unmarked(tmp_path):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A, LONG_B))
    q = ew.load_queue(s, COMMON_WS)
    for c in q:
        c["status"] = "done"
    ew.save_queue(s, COMMON_WS, q)
    assert ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A))["stale"] == 1
    ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A, LONG_B))
    assert not any(c.get("stale") for c in ew.load_queue(s, COMMON_WS))


def test_stale_running_chunk_is_not_retried_after_recovery(tmp_path, ollama):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A, LONG_B))
    q = ew.load_queue(s, COMMON_WS)
    q[1]["status"] = "running"
    ew.save_queue(s, COMMON_WS, q)
    ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A))  # B가 빠짐 → running B는 stale
    ew.recover_running(s, [COMMON_WS])
    ins = Inserted()
    asyncio.run(make_worker(s, ollama.url, ins).run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert ins.ids() == [q[0]["id"]]  # 낡은 청크는 다시 추출하지 않는다


def test_old_format_queue_file_still_works(tmp_path, ollama):
    s = make_settings(tmp_path)
    d = tmp_path / "rag" / COMMON_WS
    d.mkdir(parents=True)
    old_id = "0123456789-0000-abcdef0123"
    (d / ew.QUEUE_FILE).write_text(json.dumps({"version": 1, "chunks": [
        {"id": old_id, "docId": "old", "workspace": COMMON_WS, "text": "옛 청크: 스타포스 강화", "status": "pending",
         "attempts": 0, "lastError": None, "updatedAt": "2026-11-01T00:00:00+00:00", "via": None}]},
        ensure_ascii=False), "utf-8")
    ew.enqueue(s, COMMON_WS, "new", "새 글")
    ins = Inserted()
    asyncio.run(make_worker(s, ollama.url, ins).run_window(IN_WINDOW))
    assert old_id in ins.ids() and statuses(s) == ["done", "done"]


def test_cli_enqueue_default_doc_id_is_absolute_file_path(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("LIGHTRAG_WORKING_DIR", str(tmp_path / "rag"))
    monkeypatch.setenv("COMMON_GRAPH_PATH", str(COMMON_GRAPH))
    monkeypatch.setenv("WORKSPACE", USER_WS)
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "guide.txt").write_text("같은 이름 다른 폴더", "utf-8")
    monkeypatch.chdir(tmp_path)
    assert ew.main(["--enqueue", "a/../a/guide.txt"]) == 0
    assert ew.main(["--enqueue", str(tmp_path / "b" / "guide.txt")]) == 0
    out = capsys.readouterr().out
    assert "넣었어요" in out
    q = ew.load_queue(Settings.from_env(), USER_WS)
    assert [c["docId"] for c in q] == [f"file:{(tmp_path / 'a' / 'guide.txt').resolve()}",
                                       f"file:{(tmp_path / 'b' / 'guide.txt').resolve()}"]
    # --doc-id를 주면 그대로
    assert ew.main(["--enqueue", "a/guide.txt", "--doc-id", "https://example.invalid/g#2026-11"]) == 0
    assert ew.load_queue(Settings.from_env(), USER_WS)[-1]["docId"] == "https://example.invalid/g#2026-11"


def test_cli_enqueue_reports_removed_and_stale(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("LIGHTRAG_WORKING_DIR", str(tmp_path / "rag"))
    monkeypatch.setenv("COMMON_GRAPH_PATH", str(COMMON_GRAPH))
    monkeypatch.setenv("WORKSPACE", USER_WS)
    f = tmp_path / "doc.txt"
    f.write_text(_doc(LONG_A, LONG_B), "utf-8")
    assert ew.main(["--enqueue", str(f), "--doc-id", "d"]) == 0
    f.write_text(_doc(LONG_A), "utf-8")
    capsys.readouterr()
    assert ew.main(["--enqueue", str(f), "--doc-id", "d"]) == 0
    out = capsys.readouterr().out.strip()
    assert len(out.splitlines()) == 1 and "1개를 뺐" in out


@pytest.mark.parametrize("raw", ["{깨짐", "[]", '{"date": "2026-11-10"}', '{"date": "2026-11-10", "cloudChunks": "x"}',
                                 '{"date": 3, "cloudChunks": 1}', '{"date": "2026-11-10", "cloudChunks": -1}'])
def test_broken_usage_file_means_cap_reached(tmp_path, ollama, raw, caplog):
    s = make_settings(tmp_path, EXTRACT_FALLBACK="cloud", EXTRACT_CLOUD_DAILY_CAP="5")
    usage = tmp_path / "rag" / ew.USAGE_FILE
    usage.parent.mkdir(parents=True, exist_ok=True)
    usage.write_text(raw, "utf-8")
    with caplog.at_level("WARNING"):
        assert ew.read_cloud_usage(s, IN_WINDOW) >= 5
    assert any("사용" in r.getMessage() for r in caplog.records)
    enqueue_n(s, USER_WS, 1)
    ollama.stop()
    cloud = FakeCloud()
    summary = asyncio.run(make_worker(s, ollama.url, Inserted(), workspaces=(USER_WS,),
                                      cloud_extractor=cloud).run_window(IN_WINDOW))
    assert cloud.texts == [] and summary["stopped"] == "클라우드 하루 상한"
    # 깨진 파일은 덮어쓰지 않는다(운영자가 보도록)
    ew._add_cloud_usage(s, IN_WINDOW)
    assert usage.read_text("utf-8") == raw


def test_usage_file_missing_or_old_date_is_zero(tmp_path):
    s = make_settings(tmp_path)
    assert ew.read_cloud_usage(s, IN_WINDOW) == 0
    usage = tmp_path / "rag" / ew.USAGE_FILE
    usage.parent.mkdir(parents=True)
    usage.write_text('{"date": "2026-11-09", "cloudChunks": 7}', "utf-8")
    assert ew.read_cloud_usage(s, IN_WINDOW) == 0
    ew._add_cloud_usage(s, IN_WINDOW)
    assert ew.read_cloud_usage(s, IN_WINDOW) == 1


def test_extract_cloud_timeout_setting(tmp_path):
    assert make_settings(tmp_path).extract_cloud_timeout_s == 120
    assert make_settings(tmp_path, EXTRACT_CLOUD_TIMEOUT_S="45").extract_cloud_timeout_s == 45


def test_default_cloud_passes_extract_timeout_to_gemini(tmp_path, monkeypatch):
    import app.llm as llm_mod

    seen: dict = {}

    class FakeGemini:
        def __init__(self, api_key, model, *args, **kwargs):
            seen.update(kwargs, model=model)

    monkeypatch.setattr(llm_mod, "GeminiLLM", FakeGemini)
    s = make_settings(tmp_path, EXTRACT_FALLBACK="cloud", GEMINI_API_KEY="dummy-not-a-key", EXTRACT_CLOUD_TIMEOUT_S="77")
    assert ew._default_cloud(s, load_common_graph(COMMON_GRAPH)) is not None
    assert seen["timeout"] == 77


def test_gemini_default_timeout_unchanged_for_hover():
    import httpx

    from app.llm import GeminiLLM

    llm = GeminiLLM("dummy-not-a-key", "m")
    assert llm._client.timeout == httpx.Timeout(30.0)
    assert GeminiLLM("dummy-not-a-key", "m", timeout=120)._client.timeout == httpx.Timeout(120.0)


@pytest.mark.parametrize("ws", ["Common_x", "COMMON_maple", "common", "Common", COMMON_WS, "common-maple", "COMMON-x"])
def test_common_workspace_any_case_never_goes_to_cloud(tmp_path, ollama, ws):
    assert ew.is_common(ws)
    s = make_settings(tmp_path, EXTRACT_FALLBACK="cloud")
    enqueue_n(s, ws, 1)
    ollama.stop()
    cloud = FakeCloud()
    asyncio.run(make_worker(s, ollama.url, Inserted(), workspaces=(ws,), cloud_extractor=cloud).run_window(IN_WINDOW))
    assert cloud.texts == [] and statuses(s, ws) == ["pending"]


@pytest.mark.parametrize("ws", ["u_common", "commons", "commonx", USER_WS])
def test_non_common_workspace_names(ws):
    assert not ew.is_common(ws)


def test_reset_drops_stale_chunks_and_requeues_done(tmp_path):
    chunks = [
        {"id": "a", "status": "done"},
        {"id": "b", "status": "done", "stale": True},
        {"id": "c", "status": "running", "stale": True},
        {"id": "d", "status": "pending", "stale": True},
        {"id": "e", "status": "failed", "attempts": 3},
    ]
    out = ew.requeue_after_reset(chunks)
    # 인덱스가 지워졌으니 낡은 청크는 상태와 상관없이 뺀다. 낡지 않은 done만 pending(시도 0)으로
    assert [c["id"] for c in out] == ["a", "e"]
    assert out[0]["status"] == "pending" and out[0]["attempts"] == 0
    assert out[1]["status"] == "failed" and out[1]["attempts"] == 3


def test_reset_guard_writes_queue_without_stale(tmp_path):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A, LONG_B))
    q = ew.load_queue(s, COMMON_WS)
    for c in q:
        c["status"] = "done"
    ew.save_queue(s, COMMON_WS, q)
    ew.enqueue(s, COMMON_WS, "doc", _doc(LONG_A))  # B 청크는 stale
    with ew.reset_queue_guard(s, COMMON_WS):
        pass
    q = ew.load_queue(s, COMMON_WS)
    assert [c["text"] for c in q] == [LONG_A] and q[0]["status"] == "pending"


@pytest.mark.parametrize("text", ["", "   ", "\n\n  \t\n"])
def test_enqueue_refuses_empty_document_and_leaves_queue(tmp_path, text):
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "doc", "기존 글")
    before = (tmp_path / "rag" / COMMON_WS / ew.QUEUE_FILE).read_text("utf-8")
    with pytest.raises(ValueError, match="빈 문서"):
        ew.enqueue(s, COMMON_WS, "doc", text)
    # 같은 docId의 기존 청크를 낡은 것으로 지우지 않는다
    assert (tmp_path / "rag" / COMMON_WS / ew.QUEUE_FILE).read_text("utf-8") == before


def test_cli_enqueue_empty_file_fails(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("LIGHTRAG_WORKING_DIR", str(tmp_path / "rag"))
    monkeypatch.setenv("COMMON_GRAPH_PATH", str(COMMON_GRAPH))
    monkeypatch.setenv("WORKSPACE", USER_WS)
    f = tmp_path / "empty.txt"
    f.write_text("  \n", "utf-8")
    assert ew.main(["--enqueue", str(f)]) != 0
    assert "빈 문서는 넣을 수 없어요" in capsys.readouterr().out
    assert not (tmp_path / "rag" / USER_WS / ew.QUEUE_FILE).exists()


# ── 2단계 추출(운영 기본, T-233) ────────────────────────


def _tag_calls(fake: FakeOllama) -> list[dict]:
    return [c for c in fake.chat_calls if c["messages"][0]["content"].startswith(TAG_LINK_MARK)]


def test_extract_tag_prompt_setting_defaults_to_v2_and_validates(tmp_path):
    """T-236: 운영 2단계 프롬프트 기본 v2, EXTRACT_TAG_PROMPT=v1로 끈다. 설정 목록·기본은 app.extract와 같다."""
    from app.config import DEFAULT_EXTRACT_TAG_PROMPT, EXTRACT_TAG_PROMPTS
    from app.extract import DEFAULT_TAG_PROMPT, TAG_PROMPT_VARIANTS

    assert EXTRACT_TAG_PROMPTS == TAG_PROMPT_VARIANTS and DEFAULT_EXTRACT_TAG_PROMPT == DEFAULT_TAG_PROMPT == "v2"
    assert make_settings(tmp_path).extract_tag_prompt == "v2"
    assert make_settings(tmp_path, EXTRACT_TAG_PROMPT=" V1 ").extract_tag_prompt == "v1"
    assert make_settings(tmp_path, EXTRACT_TAG_PROMPT="v3").extract_tag_prompt == "v3"  # T-245 스위치
    with pytest.raises(ValueError, match="EXTRACT_TAG_PROMPT"):
        make_settings(tmp_path, EXTRACT_TAG_PROMPT="v4")


def test_default_worker_tag_prompt_v1_ignores_subject(tmp_path, ollama):
    """EXTRACT_TAG_PROMPT=v1이면 T-233 그대로: system에 subject 규칙이 없고, 다른 개념 subject 답도 쓴다."""
    s = make_settings(tmp_path, EXTRACT_OLLAMA_URL=ollama.url, EXTRACT_TAG_PROMPT="v1")
    text = "스타포스 강화는 메소를 내고 확률로 별을 붙인다."
    ew.enqueue(s, COMMON_WS, "doc-a", text)
    ollama.extraction = {"entities": [{"name": "스타포스 강화", "type": "게임시스템"}], "relationships": []}
    ollama.tag_content = lambda t, concept: json.dumps({"tags": [
        {"label": "확률형 강화", "confidence": 0.9, "evidence": t[:12], "subject": "다른 개념"}]}, ensure_ascii=False)
    asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
    (call,) = _tag_calls(ollama)
    assert "subject" not in call["messages"][0]["content"]
    (res,) = list((tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
    out = json.loads(res.read_text(encoding="utf-8"))
    assert [r["target"] for r in out["relationships"]] == ["확률형 강화"]


def test_extract_steps_setting_defaults_to_two_and_validates(tmp_path):
    assert make_settings(tmp_path).extract_steps == "two"
    assert make_settings(tmp_path, EXTRACT_STEPS=" One ").extract_steps == "one"
    with pytest.raises(ValueError, match="EXTRACT_STEPS"):
        make_settings(tmp_path, EXTRACT_STEPS="three")
    with pytest.raises(ValueError):
        ew.make_ollama_extractor("http://127.0.0.1:1", "gemma4:12b", load_common_graph(COMMON_GRAPH), steps="3")


def test_default_worker_runs_two_step_and_adds_selected_tag_links(tmp_path, ollama):
    """build_default_worker(설정 기본 two): 1단계 뒤 게임시스템마다 태그 연결 호출, 확신·근거·통제 어휘로 고른 것만 더함."""
    s = make_settings(tmp_path, EXTRACT_OLLAMA_URL=ollama.url)
    text = "스타포스 강화는 메소를 내고 확률로 별을 붙인다. 실패하면 장비가 파괴될 수 있다."
    ew.enqueue(s, COMMON_WS, "doc-a", text)
    # 1단계는 태그를 잇지 않는다 → 연결은 2단계에서만
    ollama.extraction = {
        "entities": [{"name": "스타포스 강화", "type": "게임시스템", "description": "장비 강화 시스템이다."},
                     {"name": "메소", "type": "재화", "description": "화폐다."}],
        "relationships": [{"source": "스타포스 강화", "target": "메소", "keywords": "비용", "description": "메소를 낸다."}],
    }
    summary = asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
    assert summary["done"] == 1 and statuses(s) == ["done"]
    tags = _tag_calls(ollama)
    assert len(tags) == 1  # 게임시스템 하나만 묻는다(재화는 안 물음)
    assert "[개념] 스타포스 강화 (게임시스템)" in tags[0]["messages"][1]["content"]
    assert text in tags[0]["messages"][1]["content"]
    (res,) = list((tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
    out = json.loads(res.read_text(encoding="utf-8"))
    names = [e["name"] for e in out["entities"]]
    # 확률형 강화(0.9, 근거가 원문)만 더해지고, 낮은 확신(단계별 비용 증가 0.4)·목록 밖 라벨은 버린다
    assert names == ["스타포스 강화", "메소", "확률형 강화"]
    link = [r for r in out["relationships"] if r["target"] == "확률형 강화"]
    assert len(link) == 1 and link[0]["source"] == "스타포스 강화" and link[0]["description"] == text[:12]


def test_extract_steps_one_skips_tag_link_calls(tmp_path, ollama):
    s = make_settings(tmp_path, EXTRACT_OLLAMA_URL=ollama.url, EXTRACT_STEPS="one")
    enqueue_n(s, COMMON_WS, 2)
    summary = asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
    assert summary["done"] == 2 and len(ollama.chat_calls) == 2 and not _tag_calls(ollama)


def test_two_step_does_not_duplicate_existing_tag_entity_or_link(tmp_path, ollama):
    """기본 가짜 1단계가 이미 스타포스 강화 → 확률형 강화를 이었으면 2단계 같은 답은 겹쳐 넣지 않는다."""
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 1)
    ins = Inserted()
    asyncio.run(make_worker(s, ollama.url, ins, steps="two").run_window(IN_WINDOW))
    assert len(_tag_calls(ollama)) == 1
    _, ents, rels = ins.calls[0]
    assert [e["name"] for e in ents] == ["스타포스 강화", "확률형 강화"]
    assert [(r["source"], r["target"]) for r in rels] == [("스타포스 강화", "확률형 강화")]


def test_two_step_drops_example_copies_before_asking(tmp_path, ollama):
    """원문에 없는 프롬프트 예시 개념(결정석)은 버리고 2단계로 묻지도 않는다."""
    s = make_settings(tmp_path)
    ew.enqueue(s, COMMON_WS, "doc-a", "몬스터파크는 하루 입장 횟수가 정해진 사냥터다.")
    ollama.extraction = {
        "entities": [{"name": "몬스터파크", "type": "게임시스템", "description": "하루 입장 횟수가 정해진 사냥터다."},
                     {"name": "결정석", "type": "게임시스템", "description": "보스 보상이다."}],
        "relationships": [{"source": "결정석", "target": "몬스터파크", "keywords": "x", "description": "버려질 관계."}],
    }
    ins = Inserted()
    asyncio.run(make_worker(s, ollama.url, ins, steps="two").run_window(IN_WINDOW))
    asked = [c["messages"][1]["content"].split("[개념] ", 1)[1].split(" (", 1)[0] for c in _tag_calls(ollama)]
    assert asked == ["몬스터파크"]
    _, ents, rels = ins.calls[0]
    assert "결정석" not in [e["name"] for e in ents]
    assert all("결정석" not in (r["source"], r["target"]) for r in rels)


def test_two_step_tag_prompt_v2_keeps_only_answers_about_the_concept(tmp_path, ollama):
    """tag_prompt="v2"(T-236): system에 subject 규칙, 답의 subject가 물은 개념(이름·별칭)과 맞는 것만 더한다."""
    s = make_settings(tmp_path)
    text = "버닝 필드는 버닝 단계가 높을수록 추가 경험치가 늘어난다. 몬파는 하루 7회까지 클리어할 수 있다."
    ew.enqueue(s, COMMON_WS, "doc-a", text)
    ollama.extraction = {"entities": [{"name": "몬파", "type": "게임시스템", "description": "던전."}],
                         "relationships": []}
    ollama.tag_content = lambda t, concept: json.dumps({"tags": [
        {"label": "한시적 배율 효과", "confidence": 0.95, "evidence": "버닝 단계가 높을수록", "subject": "버닝 필드"},
        {"label": "기간당 한도", "confidence": 0.9, "evidence": "하루 7회까지", "subject": "몬스터파크"},
    ]}, ensure_ascii=False)
    ins = Inserted()
    graph = load_common_graph(COMMON_GRAPH)
    worker = ew.ExtractWorker(s, [COMMON_WS], insert=ins, ollama_url=ollama.url,
                              extractor=ew.make_ollama_extractor(ollama.url, "gemma4:12b", graph, steps="two",
                                                                 tag_prompt="v2"))
    asyncio.run(worker.run_window(IN_WINDOW))
    (call,) = _tag_calls(ollama)
    assert '"subject"' in call["messages"][0]["content"]
    _, ents, rels = ins.calls[0]
    # 다른 개념(버닝 필드) 이야기는 버리고, 별칭(몬파)으로 물은 개념의 라벨(몬스터파크) 답은 쓴다
    assert [(r["source"], r["target"]) for r in rels] == [("몬파", "기간당 한도")]


def test_two_step_bad_tag_reply_skips_concept_but_chunk_is_done(tmp_path, ollama):
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 1)
    ollama.extraction = {"entities": [{"name": "스타포스 강화", "type": "게임시스템", "description": "강화."}],
                         "relationships": []}
    ollama.tag_content = lambda text, concept: "모르겠어요"
    ins = Inserted()
    summary = asyncio.run(make_worker(s, ollama.url, ins, steps="two").run_window(IN_WINDOW))
    assert summary["done"] == 1 and statuses(s) == ["done"]
    _, ents, rels = ins.calls[0]
    assert [e["name"] for e in ents] == ["스타포스 강화"] and rels == []


def test_two_step_mac_off_during_tag_call_fails_chunk_and_stops(tmp_path, ollama):
    """2단계 호출 중 맥이 꺼지면 1단계와 같이 청크 실패 + 창 멈춤(삽입 없음, 다음 창에 처음부터)."""
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 2)
    ollama.die_on_call = 2  # 첫 청크의 2단계 호출
    ins = Inserted()
    summary = asyncio.run(make_worker(s, ollama.url, ins, steps="two").run_window(IN_WINDOW))
    q = ew.load_queue(s, COMMON_WS)
    assert summary["stopped"] == "연결 끊김" and ins.calls == []
    assert [c["status"] for c in q] == ["failed", "pending"] and q[0]["attempts"] == 1


def test_two_step_works_without_json_mode(tmp_path, ollama):
    """MLX 러너(JSON 모드 없음, 501)에서도 두 단계 모두 format 없이 다시 보내 끝까지 간다."""
    s = make_settings(tmp_path)
    enqueue_n(s, COMMON_WS, 1)
    ollama.no_structured_output = True
    ollama.extraction = {"entities": [{"name": "스타포스 강화", "type": "게임시스템", "description": "강화."}],
                         "relationships": []}
    ins = Inserted()
    summary = asyncio.run(make_worker(s, ollama.url, ins, steps="two").run_window(IN_WINDOW))
    assert summary["done"] == 1
    _, ents, rels = ins.calls[0]
    assert [r["target"] for r in rels] == ["확률형 강화"]


# ── 1단계 태그 관계 처리(T-238) ─────────────────────────


def _verify_calls(fake: FakeOllama) -> list[dict]:
    return [c for c in fake.chat_calls if c["messages"][0]["content"].startswith(TAG_VERIFY_MARK)]


def test_extract_step1_tags_setting_default_and_validates(tmp_path):
    """EXTRACT_STEP1_TAGS: 목록·기본은 app.extract와 같고, 목록 밖이면 설정을 읽을 때 막는다."""
    from app.config import DEFAULT_EXTRACT_STEP1_TAGS, EXTRACT_STEP1_TAG_MODES
    from app.extract import DEFAULT_STEP1_TAGS, STEP1_TAG_MODES

    assert EXTRACT_STEP1_TAG_MODES == STEP1_TAG_MODES and DEFAULT_EXTRACT_STEP1_TAGS == DEFAULT_STEP1_TAGS
    assert make_settings(tmp_path).extract_step1_tags == DEFAULT_STEP1_TAGS == "verify-all"  # 운영 기본(T-238)
    assert make_settings(tmp_path, EXTRACT_STEP1_TAGS=" Verify ").extract_step1_tags == "verify"
    with pytest.raises(ValueError, match="EXTRACT_STEP1_TAGS"):
        make_settings(tmp_path, EXTRACT_STEP1_TAGS="all")
    with pytest.raises(ValueError):
        ew.make_ollama_extractor("http://127.0.0.1:1", "gemma4:12b", load_common_graph(COMMON_GRAPH), step1_tags="x")


def _step1_two_tags(ollama: FakeOllama, text: str) -> None:
    # 1단계가 스타포스 강화 → 확률형 강화(맞음)와 버닝 필드 → 기간당 한도(다른 개념 이야기)를 직접 잇는다
    ollama.extraction = {
        "entities": [{"name": "스타포스 강화", "type": "게임시스템"}, {"name": "버닝 필드", "type": "게임시스템"}],
        "relationships": [
            {"source": "스타포스 강화", "target": "확률형 강화", "keywords": "확률", "description": "확률로 강화"},
            {"source": "기간당 한도", "target": "버닝 필드", "keywords": "한도", "description": "하루 한도"},
        ],
    }
    ollama.tag_content = lambda t, concept: json.dumps({"tags": []})  # 2단계는 아무것도 안 더함


def test_worker_step1_tags_verify_keeps_only_confirmed_relations(tmp_path, ollama):
    """EXTRACT_STEP1_TAGS=verify: 1단계 태그 관계마다 확인 호출, subject가 다른 개념이면 그 관계를 버린다."""
    s = make_settings(tmp_path, EXTRACT_OLLAMA_URL=ollama.url, EXTRACT_STEP1_TAGS="verify")
    text = "스타포스 강화는 확률로 별을 붙인다. 몬스터파크는 하루 7회까지 클리어할 수 있다."
    ew.enqueue(s, COMMON_WS, "doc-a", text)
    _step1_two_tags(ollama, text)
    ollama.verify_content = lambda t, concept, label: json.dumps(
        {"ok": True, "confidence": 0.95, "evidence": "하루 7회까지" if concept == "버닝 필드" else "확률로 별을",
         "subject": "몬스터파크" if concept == "버닝 필드" else concept}, ensure_ascii=False)
    summary = asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
    assert summary["done"] == 1
    calls = _verify_calls(ollama)
    assert len(calls) == 2 and "[구조] 확률형 강화: " in calls[0]["messages"][1]["content"]
    assert text in calls[0]["messages"][1]["content"] and '"subject"' in calls[0]["messages"][0]["content"]
    (res,) = list((tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
    out = json.loads(res.read_text(encoding="utf-8"))
    assert [(r["source"], r["target"]) for r in out["relationships"]] == [("스타포스 강화", "확률형 강화")]


def test_worker_step1_tags_verify_drops_unreadable_and_keep_mode_makes_no_calls(tmp_path, ollama):
    s = make_settings(tmp_path, EXTRACT_OLLAMA_URL=ollama.url, EXTRACT_STEP1_TAGS="verify")
    text = "스타포스 강화는 확률로 별을 붙인다. 몬스터파크는 하루 7회까지 클리어할 수 있다."
    ew.enqueue(s, COMMON_WS, "doc-a", text)
    _step1_two_tags(ollama, text)
    ollama.verify_content = lambda t, concept, label: "모르겠어요"  # JSON이 아니면 확인 못 함 → 버림
    asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
    (res,) = list((tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
    assert json.loads(res.read_text(encoding="utf-8"))["relationships"] == []

    s2 = make_settings(tmp_path / "keep", EXTRACT_OLLAMA_URL=ollama.url, EXTRACT_STEP1_TAGS="keep")
    ew.enqueue(s2, COMMON_WS, "doc-a", text)
    n = len(_verify_calls(ollama))
    asyncio.run(ew.build_default_worker(s2, [COMMON_WS]).run_window(IN_WINDOW))
    assert len(_verify_calls(ollama)) == n  # keep은 확인 호출 없음
    (res,) = list((tmp_path / "keep" / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
    assert len(json.loads(res.read_text(encoding="utf-8"))["relationships"]) == 2


def test_worker_step1_tags_drop_keeps_only_step2_links(tmp_path, ollama):
    s = make_settings(tmp_path, EXTRACT_OLLAMA_URL=ollama.url, EXTRACT_STEP1_TAGS="drop")
    text = "스타포스 강화는 확률로 별을 붙인다. 몬스터파크는 하루 7회까지 클리어할 수 있다."
    ew.enqueue(s, COMMON_WS, "doc-a", text)
    _step1_two_tags(ollama, text)
    ollama.tag_content = None  # 2단계 기본 답: 확률형 강화(0.9, 근거 = 앞 12자)
    asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
    assert not _verify_calls(ollama)
    (res,) = list((tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
    rels = json.loads(res.read_text(encoding="utf-8"))["relationships"]
    # 1단계 두 관계는 버리고, 2단계가 두 개념에 더한 확률형 강화만(근거 = 2단계 답)
    assert sorted((r["source"], r["target"]) for r in rels) == [("버닝 필드", "확률형 강화"), ("스타포스 강화", "확률형 강화")]
    assert all(r["keywords"] == "추상구조" for r in rels)


def test_worker_step1_tags_verify_all_also_checks_step2_links(tmp_path, ollama):
    """verify-all: 1단계 태그 관계와 2단계가 고른 연결 모두 확인 호출, 확인을 못 넘은 2단계 연결은 더하지 않는다."""
    s = make_settings(tmp_path, EXTRACT_OLLAMA_URL=ollama.url, EXTRACT_STEP1_TAGS="verify-all",
                      EXTRACT_VERIFY_AGREE="false")  # 두 호출 일치(T-240 기본 켬)는 아래 다른 테스트에서
    text = "스타포스 강화는 확률로 별을 붙인다. 몬스터파크는 하루 7회까지 클리어할 수 있다."
    ew.enqueue(s, COMMON_WS, "doc-a", text)
    _step1_two_tags(ollama, text)
    ollama.tag_content = None  # 2단계 기본 답: 두 개념 모두 확률형 강화(근거 = 앞 12자, subject = 개념)
    # 확인: 스타포스 강화는 통과, 버닝 필드는 ok=false
    ollama.verify_content = lambda t, concept, label: json.dumps(
        {"ok": concept == "스타포스 강화", "confidence": 0.95, "evidence": t[:12], "subject": concept}, ensure_ascii=False)
    asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
    asked = [(c["messages"][1]["content"].split("[개념] ", 1)[1].split("\n", 1)[0],
              c["messages"][1]["content"].split("[구조] ", 1)[1].split(":", 1)[0]) for c in _verify_calls(ollama)]
    # 1단계 두 관계 + 2단계 새 연결 하나(스타포스 강화 → 확률형 강화는 1단계와 같은 짝이라 다시 묻지 않음, T-240)
    assert asked == [("스타포스 강화", "확률형 강화"), ("버닝 필드", "기간당 한도"), ("버닝 필드", "확률형 강화")]
    (res,) = list((tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
    rels = json.loads(res.read_text(encoding="utf-8"))["relationships"]
    assert [(r["source"], r["target"]) for r in rels] == [("스타포스 강화", "확률형 강화")]


def test_extract_verify_prompt_setting_defaults_to_v2_and_validates(tmp_path):
    from app.config import DEFAULT_EXTRACT_VERIFY_PROMPT, EXTRACT_VERIFY_PROMPTS
    from app.extract import DEFAULT_TAG_VERIFY, TAG_VERIFY_VARIANTS

    assert EXTRACT_VERIFY_PROMPTS == TAG_VERIFY_VARIANTS and DEFAULT_EXTRACT_VERIFY_PROMPT == DEFAULT_TAG_VERIFY == "v2"
    assert make_settings(tmp_path).extract_verify_prompt == "v2"
    assert make_settings(tmp_path, EXTRACT_VERIFY_PROMPT=" V1 ").extract_verify_prompt == "v1"
    with pytest.raises(ValueError, match="EXTRACT_VERIFY_PROMPT"):
        make_settings(tmp_path, EXTRACT_VERIFY_PROMPT="v9")


def test_default_worker_verifies_with_v2_prompt_and_v1_switch(tmp_path, ollama):
    """기본 워커(verify-all, 확인 v2): 2단계 연결도 확인 호출. EXTRACT_VERIFY_PROMPT=v1이면 처음 판 system."""
    text = "스타포스 강화는 메소를 내고 확률로 별을 붙인다."
    ollama.extraction = {"entities": [{"name": "스타포스 강화", "type": "게임시스템"}], "relationships": []}
    for sub, env, rule in (("a", {}, True), ("b", {"EXTRACT_VERIFY_PROMPT": "v1"}, False)):
        s = make_settings(tmp_path / sub, EXTRACT_OLLAMA_URL=ollama.url, **env)
        ew.enqueue(s, COMMON_WS, "doc-a", text)
        n = len(_verify_calls(ollama))
        asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
        calls = _verify_calls(ollama)[n:]
        assert len(calls) == 1 and ("[개념]의 일부" in calls[0]["messages"][0]["content"]) is rule
        (res,) = list((tmp_path / sub / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
        assert [r["target"] for r in json.loads(res.read_text(encoding="utf-8"))["relationships"]] == ["확률형 강화"]


# ── T-240: 재현율 선택지(개념 범위·subject 엄격·두 호출 일치·확인 v3) ─────────────


def test_extract_recall_settings_match_extract_and_validate(tmp_path):
    from app.config import (DEFAULT_EXTRACT_SUBJECT_MATCH, DEFAULT_EXTRACT_TAG_TYPES, EXTRACT_SUBJECT_MATCHES,
                            EXTRACT_TAG_TYPES)
    from app.extract import DEFAULT_SUBJECT_MATCH, DEFAULT_TAG_LINK_TYPES, SUBJECT_MATCH_MODES, TAG_LINK_TYPE_MODES

    assert EXTRACT_TAG_TYPES == TAG_LINK_TYPE_MODES and DEFAULT_EXTRACT_TAG_TYPES == DEFAULT_TAG_LINK_TYPES
    assert EXTRACT_SUBJECT_MATCHES == SUBJECT_MATCH_MODES and DEFAULT_EXTRACT_SUBJECT_MATCH == DEFAULT_SUBJECT_MATCH
    s = make_settings(tmp_path, EXTRACT_TAG_TYPES=" Wide ", EXTRACT_SUBJECT_MATCH="STRICT", EXTRACT_VERIFY_AGREE="true")
    assert (s.extract_tag_types, s.extract_subject_match, s.extract_verify_agree) == ("wide", "strict", True)
    assert make_settings(tmp_path, EXTRACT_VERIFY_AGREE="0").extract_verify_agree is False
    from app.config import DEFAULT_EXTRACT_VERIFY_AGREE
    from app.extract import DEFAULT_VERIFY_AGREE
    assert DEFAULT_EXTRACT_VERIFY_AGREE is DEFAULT_VERIFY_AGREE is True  # 운영 기본 켬(T-240)
    assert make_settings(tmp_path).extract_verify_agree is True
    assert make_settings(tmp_path, EXTRACT_VERIFY_PROMPT="v3").extract_verify_prompt == "v3"
    with pytest.raises(ValueError, match="EXTRACT_TAG_TYPES"):
        make_settings(tmp_path, EXTRACT_TAG_TYPES="all")
    with pytest.raises(ValueError, match="EXTRACT_SUBJECT_MATCH"):
        make_settings(tmp_path, EXTRACT_SUBJECT_MATCH="loose")
    with pytest.raises(ValueError):
        ew.make_ollama_extractor("http://127.0.0.1:1", "gemma4:12b", load_common_graph(COMMON_GRAPH), tag_types="all")


def test_worker_wide_asks_rule_like_items_and_agree_skips_verify(tmp_path, ollama):
    """wide: 규칙처럼 쓰인 지역도 2단계로 묻는다. agree: 1단계 관계와 2단계 연결이 같은 짝은 확인 호출 없이 남긴다."""
    s = make_settings(tmp_path, EXTRACT_OLLAMA_URL=ollama.url, EXTRACT_STEP1_TAGS="verify-all",
                      EXTRACT_TAG_TYPES="wide", EXTRACT_VERIFY_AGREE="true")
    text = "스타포스 강화는 확률로 별을 붙인다.\n무릉도장은 하루 1회 입장 가능.\n메소"
    ew.enqueue(s, COMMON_WS, "doc-a", text)
    ollama.extraction = {
        "entities": [{"name": "스타포스 강화", "type": "게임시스템"}, {"name": "무릉도장", "type": "지역"},
                     {"name": "메소", "type": "재화"}],
        "relationships": [{"source": "스타포스 강화", "target": "확률형 강화", "keywords": "확률", "description": "확률"}],
    }
    ollama.tag_content = None  # 2단계 기본 답: 확률형 강화(subject = 개념)
    ollama.verify_content = lambda t, concept, label: json.dumps({"ok": False}, ensure_ascii=False)
    asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
    asked = [c["messages"][1]["content"].split("[개념] ", 1)[1].split("\n", 1)[0] for c in _tag_calls(ollama)]
    assert asked == ["스타포스 강화 (게임시스템)", "무릉도장 (지역)"]  # 메소는 규칙 표지가 없어 안 물음
    verified = [c["messages"][1]["content"].split("[개념] ", 1)[1].split("\n", 1)[0] for c in _verify_calls(ollama)]
    assert verified == ["무릉도장"]  # 스타포스 강화 → 확률형 강화는 두 호출이 같아 확인 없이
    (res,) = list((tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
    rels = json.loads(res.read_text(encoding="utf-8"))["relationships"]
    assert [(r["source"], r["target"]) for r in rels] == [("스타포스 강화", "확률형 강화")]


def test_worker_subject_strict_drops_shorter_subject(tmp_path, ollama):
    s = make_settings(tmp_path, EXTRACT_OLLAMA_URL=ollama.url, EXTRACT_STEP1_TAGS="keep", EXTRACT_SUBJECT_MATCH="strict")
    text = "무릉도장 포인트샵에서 무릉도장 포인트로 산다. 무릉도장은 하루 1회까지."
    ew.enqueue(s, COMMON_WS, "doc-a", text)
    ollama.extraction = {"entities": [{"name": "무릉도장 포인트샵", "type": "게임시스템"}], "relationships": []}
    ollama.tag_content = lambda t, concept: json.dumps({"tags": [
        {"label": "기간당 한도", "confidence": 0.9, "evidence": "하루 1회까지", "subject": "무릉도장"}]}, ensure_ascii=False)
    asyncio.run(ew.build_default_worker(s, [COMMON_WS]).run_window(IN_WINDOW))
    (res,) = list((tmp_path / "rag" / COMMON_WS / ew.RESULTS_DIR).glob("*.json"))
    assert json.loads(res.read_text(encoding="utf-8"))["relationships"] == []
