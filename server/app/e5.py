"""점수 순위용 e5 임베딩(T-241, RESCORE_EMBEDDER=e5): 브라우저 확장과 같은 벡터 공간에서 점수를 매긴다.

- 질의는 Node 보조 프로세스(server/e5/embed.mjs)가 onnxruntime-web WASM으로 임베딩한다. 확장 오프스크린과 같은
  런타임·토크나이저·풀링이라 같은 글이면 비트 단위로 같은 벡터가 나온다(네이티브 onnxruntime은 int8 커널이 달라 다르다, ADR 0011).
- 그래프 글(노드·태그)은 확장이 싣고 다니는 미리 계산 벡터(extension/data/vectors/<관심사>.json, ADR 0015)를 쓴다.
  키는 sha1(접두어 없는 글)이고 embedderId·passagePrefix가 admin.json과 같을 때만 쓴다. 없는 글만 보조 프로세스로 임베딩한다.
- 묶음 없이 한 글씩 보낸다(ADR 0011). 보조 프로세스는 첫 임베딩 때 띄우고, 죽으면 다음 요청 때 다시 띄운다.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import shutil
import struct
from pathlib import Path
from typing import Any, Sequence

log = logging.getLogger(__name__)

SIDECAR_SCRIPT = Path(__file__).resolve().parents[1] / "e5" / "embed.mjs"
E5_EMBEDDER_ID = "Xenova/multilingual-e5-base@q8"
VECTOR_FILE_FORMAT = 1
VECTOR_ENCODING = "f32le-base64"
# 보조 프로세스 준비(모델 읽기)와 한 글 임베딩의 시간 한도(초). 준비는 맥에서 약 2초, 한 문장은 약 0.12초
READY_TIMEOUT_S = 120.0
EMBED_TIMEOUT_S = 30.0


class E5Unavailable(Exception):
    """보조 프로세스를 띄우지 못했거나 응답이 이상할 때."""


def text_hash(text: str) -> str:
    """미리 계산 벡터의 키(확장 vecCache·build-vectors와 같다): 접두어 없는 글의 sha1."""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def decode_vector(b64: Any, dim: int) -> list[float] | None:
    """f32le base64 → 실수 목록. 길이가 dim과 다르거나 해독이 안 되면 None(precomputed-vectors.js decodeVector와 같다)."""
    if not isinstance(b64, str):
        return None
    try:
        raw = base64.b64decode(b64, validate=True)
    except ValueError:
        return None
    if len(raw) != dim * 4:
        return None
    return list(struct.unpack(f"<{dim}f", raw))


def load_precomputed(path: str | os.PathLike | None, embedder_id: str, passage_prefix: str) -> dict[str, list[float]]:
    """미리 계산 벡터 파일 → {sha1: 벡터}. 파일이 없거나 형식·임베더·접두어가 다르면 경고하고 빈 dict(모두 보조 프로세스로)."""
    if not path:
        return {}
    try:
        f = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.warning("미리 계산 벡터를 읽지 못해 그래프 글을 모두 임베딩해요: %s (%s)", path, type(e).__name__)
        return {}
    if not isinstance(f, dict) or f.get("format") != VECTOR_FILE_FORMAT or f.get("encoding") != VECTOR_ENCODING:
        log.warning("미리 계산 벡터 형식이 달라 쓰지 않아요: %s", path)
        return {}
    if f.get("embedderId") != embedder_id or (f.get("passagePrefix") or "") != (passage_prefix or ""):
        log.warning("미리 계산 벡터의 임베더·접두어가 달라 쓰지 않아요: %s (%s, %r)", path, f.get("embedderId"),
                    f.get("passagePrefix"))
        return {}
    dim = f.get("dim")
    out = {}
    for h, b in (f.get("vectors") or {}).items():
        v = decode_vector(b, dim) if isinstance(dim, int) else None
        if v is not None:
            out[h] = v
    return out


def e5_prefixes(admin_config_path: str | os.PathLike | None) -> tuple[str, str, str]:
    """admin.json embedding의 (embedderId, queryPrefix, passagePrefix). 모델이 e5-base q8이 아니면 ValueError."""
    data = json.loads(Path(admin_config_path).read_text(encoding="utf-8")) if admin_config_path else {}
    emb = data.get("embedding") or {}
    embedder_id = f"{emb.get('model')}@{emb.get('dtype') or 'q8'}"
    if embedder_id != E5_EMBEDDER_ID:
        raise ValueError(f"RESCORE_EMBEDDER=e5는 확장 검색 모델이 {E5_EMBEDDER_ID}일 때만 돼요(admin.json: {embedder_id})")
    return embedder_id, emb.get("queryPrefix") or "", emb.get("passagePrefix") or ""


class E5Sidecar:
    """Node 보조 프로세스 하나. embed(texts)는 한 글씩 차례로 보낸다(잠금으로 줄 세움)."""

    def __init__(self, model_dir: str, node: str = "node", script: str | os.PathLike = SIDECAR_SCRIPT) -> None:
        self._model_dir = model_dir
        self._node = node
        self._script = str(script)
        self._proc: asyncio.subprocess.Process | None = None
        self._lock: asyncio.Lock | None = None

    async def _start(self) -> asyncio.subprocess.Process:
        if not Path(self._model_dir, "onnx", "model_quantized.onnx").is_file():
            raise E5Unavailable(f"e5 모델 파일이 없어요: {self._model_dir}/onnx/model_quantized.onnx (E5_MODEL_DIR)")
        try:
            proc = await asyncio.create_subprocess_exec(
                self._node, self._script, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                env={**os.environ, "E5_MODEL_DIR": self._model_dir}, limit=1 << 22)
        except OSError as e:
            raise E5Unavailable(f"e5 보조 프로세스를 띄우지 못했어요({self._node}): {type(e).__name__}") from e
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), READY_TIMEOUT_S)
            msg = json.loads(line) if line.strip() else {}
        except (asyncio.TimeoutError, ValueError):
            msg = {}
        if not msg.get("ready"):
            await self._reap(proc)
            raise E5Unavailable(f"e5 보조 프로세스가 준비되지 않았어요: {msg.get('error') or '응답 없음'}")
        log.info("e5 보조 프로세스 준비: %s (%s)", msg.get("model"), msg.get("runtime"))
        return proc

    async def _one(self, text: str) -> list[float]:
        if self._proc is None or self._proc.returncode is not None:
            self._proc = await self._start()
        proc = self._proc
        try:
            proc.stdin.write((json.dumps({"text": text}, ensure_ascii=False) + "\n").encode("utf-8"))
            await proc.stdin.drain()
            line = await asyncio.wait_for(proc.stdout.readline(), EMBED_TIMEOUT_S)
        except (OSError, asyncio.TimeoutError) as e:
            self._proc = None
            await self._reap(proc)
            raise E5Unavailable(f"e5 임베딩 실패: {type(e).__name__}") from e
        if not line:
            self._proc = None
            await self._reap(proc)
            raise E5Unavailable("e5 보조 프로세스가 끝났어요")
        msg = json.loads(line)
        if "vec" not in msg:
            raise E5Unavailable(f"e5 임베딩 실패: {msg.get('error')}")
        return [float(x) for x in msg["vec"]]

    @staticmethod
    async def _reap(proc: asyncio.subprocess.Process) -> None:
        """끝났거나 이상한 프로세스를 끝내고 거둔다(좀비·닫힌 이벤트 루프 경고를 남기지 않게)."""
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        if proc.stdin is not None:
            proc.stdin.close()

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            return [await self._one(t) for t in texts]

    async def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                await self._reap(proc)


def missing_reason(model_dir: str, node: str = "node", script: str | os.PathLike = SIDECAR_SCRIPT) -> str | None:
    """보조 프로세스를 띄울 준비가 안 됐으면 이유(한국어, 할 일 포함), 됐으면 None. 프로세스는 띄우지 않는다.

    RESCORE_EMBEDDER=e5(기본)인데 이게 None이 아니면 검색은 503이다. 조용히 index(bge-m3)로 바꾸지 않는다:
    순위가 브라우저와 달라지는데(평가셋 41 → 26/44) 응답만 보고는 알 수 없어서다.
    """
    if not (shutil.which(node) or Path(node).is_file()):
        return f"e5 점수 순위에 node가 필요해요({node}, E5_NODE). 도커는 e5 대상 이미지를 쓰거나 RESCORE_EMBEDDER=index로 되돌려요."
    if not Path(model_dir, "onnx", "model_quantized.onnx").is_file():
        return (f"e5 모델 파일이 없어요({model_dir}, E5_MODEL_DIR). python e5/fetch_model.py <폴더>로 받거나 "
                "RESCORE_EMBEDDER=index로 되돌려요.")
    here = Path(script).resolve().parent
    if not any((d / "node_modules" / "onnxruntime-web").is_dir() for d in (here, *here.parents)):
        return "e5 보조 프로세스의 node_modules(onnxruntime-web)가 없어요. server/e5에서 npm ci를 하거나 RESCORE_EMBEDDER=index로 되돌려요."
    return None
