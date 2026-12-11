"""검색기 인터페이스, 후보(Candidate), 실제 LightRAG 검색기 골격.

Candidate 필드는 확장 extension/lib/retrieval.js retrieve() 결과 항목과 같다.
LightRAG 맥락 속 개체는 공통 그래프 노드로 바꿔서만 쓴다. 그래프에 없는 개체는 버린다(근거 밖 사실 금지).
LazyLightRAGRetriever는 시드된 인덱스(T-403)를 첫 검색 때 한 번만 열어 LightRAGRetriever에 넘긴다.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol

from . import rescore
from .e5 import text_hash

log = logging.getLogger(__name__)


@dataclass
class Candidate:
    id: str
    label: str
    source: str
    facts: list[str]
    score: float
    direct: float
    tag: dict[str, Any] | None  # {id, label, desc, sim}
    otherTags: list[str] = field(default_factory=list)
    neighbors: list[dict[str, Any]] = field(default_factory=list)  # {label, rel, dir}


class Retriever(Protocol):
    async def candidates(self, sentence: str, hl: list[str], ll: list[str], top_k: int = 3) -> list[Candidate]: ...


class RetrieverUnavailable(Exception):
    """검색 인덱스가 없거나 준비되지 않았을 때(503).

    reason은 사용자에게 그대로 보여 줄 한국어 안내(무엇을 해야 하는지)다. 내부 오류처럼 보여 줄 게 없으면 None.
    """

    def __init__(self, message: str, reason: str | None = None, user_message: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        # 응답에 보일 짧은 문구. 없으면 파이프라인의 "검색 인덱스가 아직 준비되지 않았어요."
        self.user_message = user_message


class RetrieverError(Exception):
    """검색 중 LightRAG 쪽에서 예외가 났을 때(502)."""


def build_candidate(node: dict[str, Any], graph: dict[str, Any], tag_id: str | None = None,
                    score: float = 0.0, direct: float = 0.0, tag_sim: float = 0.0) -> Candidate:
    """공통 그래프 노드 하나를 retrieve() 결과 항목 모양으로 바꾼다."""
    tag_by_id = {t["id"]: t for t in graph.get("tags", [])}
    label_by_id = {n["id"]: n["label"] for n in graph.get("nodes", [])}
    node_tags = node.get("tags", [])
    if tag_id not in node_tags:
        tag_id = None
    tag = None
    if tag_id:
        t = tag_by_id.get(tag_id, {})
        tag = {"id": tag_id, "label": t.get("label"), "desc": t.get("desc"), "sim": round(tag_sim, 4)}
    neighbors = []
    for e in graph.get("edges", []):
        if e.get("from") == node["id"] or e.get("to") == node["id"]:
            out = e.get("from") == node["id"]
            other = e.get("to") if out else e.get("from")
            neighbors.append({"label": label_by_id.get(other), "rel": e.get("rel"), "dir": "out" if out else "in"})
    return Candidate(
        id=node["id"],
        label=node["label"],
        # 서버는 공통 그래프만 다룬다(오버레이는 L3 이후, 규칙 3)
        source=node.get("source", "common"),
        facts=list(node.get("facts", [])),
        score=round(score, 4),
        direct=round(direct, 4),
        tag=tag,
        otherTags=[tag_by_id[t]["label"] for t in node_tags if t != tag_id and t in tag_by_id],
        neighbors=neighbors,
    )


_ENTITY_BLOCK = re.compile(r"Knowledge Graph Data \(Entity\):\s*```(?:json)?\s*\n(.*?)```", re.S)


def parse_context_entities(context: str) -> list[str]:
    """LightRAG 맥락(kg_query_context)의 개체 블록에서 개체 이름을 순서대로(중복 없이)꺼낸다.

    문서 청크 블록 안의 글은 보지 않는다.
    """
    m = _ENTITY_BLOCK.search(context or "")
    if not m:
        return []
    names: list[str] = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        name = obj.get("entity") if isinstance(obj, dict) else None
        if isinstance(name, str) and (name := name.strip()) and name not in names:
            names.append(name)
    return names


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def context_nodes(context: str, graph: dict[str, Any]) -> list[dict[str, Any]]:
    """맥락 속 개체를 공통 그래프 노드(id 또는 라벨로 찾음)로 바꾼다. 맥락 순서, 중복 없음. 그래프에 없는 개체는 버린다."""
    lookup: dict[str, dict[str, Any]] = {}
    for n in graph.get("nodes", []):
        lookup.setdefault(_norm(n["id"]), n)
        lookup.setdefault(_norm(n["label"]), n)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in parse_context_entities(context):
        node = lookup.get(_norm(name))
        if node and node["id"] not in seen:
            seen.add(node["id"])
            out.append(node)
    return out


def context_to_candidates(context: str, graph: dict[str, Any], hl: list[str], top_k: int = 3) -> list[Candidate]:
    """맥락 속 개체를 공통 그래프 노드로 바꿔 상위 top_k개(RANK_MODE=context).

    LightRAG 맥락에는 노드별 점수가 없어서 순위로 점수를 매긴다(1위 1.0, 아래로 0.1씩).
    direct(직접 유사도)는 알 수 없어 0으로 둔다. hl 태그가 노드 태그에 있으면 그것을 맞은 태그로 본다.
    """
    hl_set = set(hl)
    tag_label = {t["id"]: t.get("label") for t in graph.get("tags", [])}
    out: list[Candidate] = []
    for rank, node in enumerate(context_nodes(context, graph)[:top_k]):
        tag_id = next((t for t in node.get("tags", []) if tag_label.get(t) in hl_set), None)
        out.append(build_candidate(node, graph, tag_id=tag_id, score=max(0.0, 1.0 - 0.1 * rank),
                                   direct=0.0, tag_sim=1.0 if tag_id else 0.0))
    return out


EmbedFn = Callable[[list[str]], Awaitable[Any]]


class Rescorer:
    """RANK_MODE=score(T-183): 문장 벡터로 브라우저와 같은 점수식(app/rescore.py)을 매겨 후보를 고른다.

    그래프 벡터(태그·노드 글, embedItems와 같은 글)는 첫 검색 때 한 번 한 글씩 임베딩해 메모리에 둔다.
    질의도 한 문장씩이다(ADR 0011: 묶음에 따라 벡터가 달라지지 않게). bge-m3는 query/passage 접두어가 없다.
    e5(T-241)는 확장과 같은 접두어를 붙이고, precomputed(sha1(접두어 없는 글) → 벡터)에 있는 그래프 글은 임베딩하지 않는다.
    """

    def __init__(self, graph: dict[str, Any], retrieval: dict[str, Any], embed: EmbedFn, *,
                 query_prefix: str = "", passage_prefix: str = "",
                 precomputed: dict[str, list[float]] | None = None, closer: Callable[[], Awaitable[None]] | None = None
                 ) -> None:
        self._graph = graph
        self._retrieval = rescore.retrieval_for(retrieval, graph)
        self._embed = embed
        self._query_prefix = query_prefix
        self._passage_prefix = passage_prefix
        self._precomputed = precomputed or {}
        self._closer = closer
        self._vecs: dict[str, list[float]] | None = None
        self._lock: asyncio.Lock | None = None
        self.embedded_graph_texts = 0  # 미리 계산 벡터에 없어 임베딩한 그래프 글 수(확인용)

    async def _one(self, text: str) -> list[float]:
        out = await self._embed([text])
        return [float(x) for x in out[0]]

    async def _graph_vecs(self) -> dict[str, list[float]]:
        if self._vecs is not None:
            return self._vecs
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._vecs is None:
                vecs = {}
                for key, text in rescore.embed_items(self._graph, self._retrieval):
                    pre = self._precomputed.get(text_hash(text)) if self._precomputed else None
                    if pre is None:
                        pre = await self._one(self._passage_prefix + text)
                        self.embedded_graph_texts += 1
                    vecs[key] = pre
                self._vecs = vecs
        return self._vecs

    async def rank(self, sentence: str, pool: list[str] | None, top_k: int = 3) -> list[Candidate]:
        vecs = await self._graph_vecs()
        q = await self._one(self._query_prefix + sentence)
        scored = rescore.score_nodes(q, self._graph, vecs, self._retrieval, alias_text=sentence, pool=pool, top_k=top_k)
        return [build_candidate(c["node"], self._graph, tag_id=c["tagId"], score=c["score"], direct=c["direct"],
                                tag_sim=c["tagSim"]) for c in scored]

    async def close(self) -> None:
        if self._closer is not None:
            await self._closer()


class LightRAGRetriever:
    """LightRAG 인스턴스(aquery를 가진 객체)에 맥락만 물어 공통 그래프 후보로 바꾼다.

    rag가 None이면 인덱스가 아직 없는 것(T-403 전)이라 RetrieverUnavailable을 던진다.
    """

    def __init__(self, rag: Any, graph: dict[str, Any], rescorer: Rescorer | None = None,
                 pool: str = "lightrag", pool_k: int = 80) -> None:
        self._rag = rag
        self._graph = graph
        # rescorer가 있으면 RANK_MODE=score: LightRAG에서 넓게(pool_k) 받아 점수로 다시 매긴다(T-183)
        self._rescorer = rescorer
        self._pool = pool
        self._pool_k = pool_k

    async def candidates(self, sentence: str, hl: list[str], ll: list[str], top_k: int = 3) -> list[Candidate]:
        if self._rescorer is not None and self._pool == "graph":
            # 비교용: LightRAG 없이 공통 그래프 전체를 점수로(브라우저와 같은 방식, 임베더만 bge-m3)
            return await self._rescore(sentence, None, top_k)
        if self._rag is None:
            raise RetrieverUnavailable("LightRAG 인덱스가 없어요.")
        # 무거운 패키지라 실제로 물을 때만 불러온다(앱 생성·import 때는 안 부른다)
        from lightrag import QueryParam

        hl, ll = list(hl), list(ll)
        if not hl and not ll:
            # 둘 다 비면 LightRAG가 자기 키워드 LLM(get_keywords_from_query)을 부른다.
            # 그러면 클라우드 밖 LLM·통제 어휘 밖 키워드가 끼어들 수 있어(규칙 8·9) 문장 자체를 ll로 넘긴다
            ll = [sentence]
        # 리랭커 모델을 두지 않는다(켜 두면 매 검색마다 "모델 없음" 경고가 남는다)
        wide = {} if self._rescorer is None else {
            # 점수로 다시 매길 후보를 넓게 받는다. 개체 블록이 토큰 예산에 잘리지 않게 예산도 넉넉히
            "top_k": self._pool_k, "max_entity_tokens": 40000, "max_relation_tokens": 40000, "max_total_tokens": 120000}
        param = QueryParam(mode="hybrid", hl_keywords=hl, ll_keywords=ll, only_need_context=True,
                           enable_rerank=False, **wide)
        try:
            context = await self._rag.aquery(sentence, param=param)
        except Exception as e:  # LightRAG 내부 오류는 종류가 많아 한 가지로 감싼다
            raise RetrieverError(f"LightRAG 검색 실패: {type(e).__name__}") from e
        context = context if isinstance(context, str) else ""
        if self._rescorer is None:
            return context_to_candidates(context, self._graph, hl, top_k)
        return await self._rescore(sentence, [n["id"] for n in context_nodes(context, self._graph)], top_k)

    async def _rescore(self, sentence: str, pool: list[str] | None, top_k: int) -> list[Candidate]:
        try:
            return await self._rescorer.rank(sentence, pool, top_k)
        except Exception as e:  # 임베딩 서버(Ollama) 연결·응답 오류
            raise RetrieverError(f"점수 순위 임베딩 실패: {type(e).__name__}") from e


def make_rescorer(s: Any, graph: dict[str, Any], index_embed: Callable[[], EmbedFn]) -> Rescorer:
    """설정(RESCORE_EMBEDDER)에 맞는 Rescorer.

    index: 인덱스와 같은 임베딩 함수(bge-m3, T-183). e5(기본): 확장과 같은 e5-base q8 WASM 보조 프로세스 + 미리 계산 그래프 벡터(T-241).
    e5 준비(node·모델·node_modules)가 안 됐으면 RetrieverUnavailable(503, 이유에 할 일). index로 몰래 바꾸지 않는다.
    """
    retrieval = rescore.load_retrieval(s.admin_config_path)
    if getattr(s, "rescore_embedder", "index") != "e5":
        return Rescorer(graph, retrieval, index_embed())
    from . import e5

    reason = e5.missing_reason(s.e5_model_dir, node=s.e5_node)
    if reason:
        log.error("e5 점수 순위를 쓸 수 없어요: %s", reason)
        raise RetrieverUnavailable(f"e5 준비 안 됨: {reason}", reason=reason,
                                   user_message="검색 모델이 아직 준비되지 않았어요.")
    embedder_id, qp, pp = e5.e5_prefixes(s.admin_config_path)
    pre = e5.load_precomputed(s.vectors_path, embedder_id, pp)
    side = e5.E5Sidecar(s.e5_model_dir, node=s.e5_node)
    return Rescorer(graph, retrieval, side.embed, query_prefix=qp, passage_prefix=pp, precomputed=pre, closer=side.close)


class LazyLightRAGRetriever:
    """설정의 작업 디렉터리에 시드된 인덱스가 있으면 첫 검색 때 LightRAG를 열어 검색한다.

    - 앱 생성·import 때는 아무것도 열지 않는다.
    - 인덱스 파일이 없거나 seed-meta.json이 지금 설정과 다르면 RetrieverUnavailable(503, 이유 포함). 없다는 결과는 기억하지 않아, 나중에 시드하면 재시작 없이 쓴다.
      없을 때 열지 않으므로 빈 인덱스를 만들지도 않는다.
    - 동시에 들어온 첫 요청들은 잠금으로 줄 세워 LightRAG를 한 번만 연다.
    - 열다가 실패하면 RetrieverUnavailable(503)로 바꾸고, 다음 요청 때 다시 시도한다.
    - 시드 주입과 같은 open_rag(토크나이저·임베딩 함수)를 쓴다. 차원·토크나이저가 달라지면 벡터가 안 맞는다.
    """

    def __init__(self, settings: Any, graph: dict[str, Any]) -> None:
        self._settings = settings
        self._graph = graph
        self._rag: Any = None
        self._inner: LightRAGRetriever | None = None
        self._lock: asyncio.Lock | None = None

    async def _ensure(self) -> LightRAGRetriever:
        if self._inner is not None:
            return self._inner
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._inner is not None:  # 기다리는 동안 다른 요청이 열었다
                return self._inner
            # lightrag는 무거워서 실제로 열 때만 불러온다
            from . import rag as rag_mod

            # 인덱스 파일과 시드 기록(seed-meta.json)이 지금 설정(그래프 판본·임베딩)과 맞을 때만 연다(T-140).
            # 안 맞으면 열지 않는다(차원이 다른 벡터를 섞거나 옛 그래프로 답하지 않게)
            ready, reason = rag_mod.index_status(self._settings)
            if not ready:
                log.warning("검색 인덱스 준비 안 됨(%s/%s): %s", self._settings.lightrag_working_dir,
                            self._settings.workspace, reason)
                raise RetrieverUnavailable(f"인덱스 준비 안 됨: {reason}", reason=reason)
            s = self._settings
            rescorer = None
            if getattr(s, "rank_mode", "context") == "score":
                # 가중치·감점·별칭은 확장 admin.json. e5 준비가 안 됐으면 여기서 503(LightRAG를 열기 전에)
                rescorer = make_rescorer(s, self._graph, lambda: rag_mod.make_embedding_func(s))
            try:
                rag = await rag_mod.open_rag(self._settings)
            except Exception as e:  # 저장소 파일 손상·권한 등
                log.error("LightRAG를 열지 못함: %s: %s", type(e).__name__, e)
                raise RetrieverUnavailable(f"LightRAG를 열지 못했어요: {type(e).__name__}") from e
            self._rag = rag
            self._inner = LightRAGRetriever(rag=rag, graph=self._graph, rescorer=rescorer,
                                            pool=getattr(s, "rescore_pool", "lightrag"),
                                            pool_k=getattr(s, "rescore_pool_k", 80))
            log.info("LightRAG 인덱스를 열었어요: %s", rag_mod.workspace_dir(self._settings))
            return self._inner

    async def candidates(self, sentence: str, hl: list[str], ll: list[str], top_k: int = 3) -> list[Candidate]:
        inner = await self._ensure()
        return await inner.candidates(sentence, hl, ll, top_k)

    async def close(self) -> None:
        """앱 종료 때 저장소를 닫는다. 열지 않았으면 아무것도 하지 않는다."""
        rag, inner, self._rag, self._inner = self._rag, self._inner, None, None
        if inner is not None and inner._rescorer is not None:
            await inner._rescorer.close()  # e5 보조 프로세스
        if rag is not None:
            await rag.finalize_storages()
