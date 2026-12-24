"""Retrieval orchestration: BM25 / vector / hybrid (RRF) over the one real index.

Design rules enforced here (each has tests):

* every arm applies identical, server-fixed eligibility filters (``scope_filters``); a forged
  corpus/tenant input has nowhere to go because none exists;
* an arm returns at most ``depth`` candidates; fusion/aggregation happen in the application;
* totals are honest: lexical keeps the engine's (``eq``/``gte``) count; vector and hybrid report
  the number of *candidates considered* with relation ``candidates`` - never a global match count;
* semantic modes never silently turn into lexical: either an explicit error, or (only when the
  caller opts in with ``allow_degraded``) lexical results *labelled* as degraded;
* the same ``collapse`` step turns sections into documents for every mode.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from contextforge.access.scope import SearchScope
from contextforge.retrieval.embeddings import Embedder, EmbeddingError, ModelUnavailable
from contextforge.retrieval.fusion import collapse_to_parents, rrf
from contextforge.search.backend import (
    ModelMismatch,
    PublicSearchQuery,
    PublicVectorQuery,
    SearchBackend,
    SearchHit,
    VectorSearchUnavailable,
)

log = logging.getLogger("contextforge.retrieval")

Mode = Literal["bm25", "vector", "hybrid", "bm25_ident"]
Unit = Literal["section", "document"]
SEMANTIC_MODES = {"vector", "hybrid"}


class SemanticUnavailable(RuntimeError):
    """A semantic mode was requested but cannot be served (safe message, short code)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EmbedderProvider:
    """Lazy, thread-safe holder for the embedder; remembers a failure briefly (no hammering)."""

    def __init__(self, factory: Callable[[], Embedder] | None, retry_after_s: float = 30.0) -> None:
        self._factory = factory
        self._embedder: Embedder | None = None
        self._failed_until = 0.0
        self._retry_after_s = retry_after_s
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return self._factory is not None

    def peek(self) -> Embedder | None:
        return self._embedder

    def get(self) -> Embedder:
        if self._factory is None:
            raise ModelUnavailable("no embedding model is configured")
        if self._embedder is not None:
            return self._embedder
        with self._lock:
            if self._embedder is not None:
                return self._embedder
            if time.monotonic() < self._failed_until:
                raise ModelUnavailable("embedding model is unavailable (recent load failure)")
            try:
                self._embedder = self._factory()
            except ModelUnavailable:
                self._failed_until = time.monotonic() + self._retry_after_s
                raise
            return self._embedder


@dataclass(frozen=True)
class RetrievalRequest:
    text: str
    mode: Mode = "bm25"
    unit: Unit = "section"
    limit: int = 10
    offset: int = 0
    depth: int = 100
    rrf_k: int = 60
    repo: str | None = None
    state: str | None = None
    source_type: str | None = None
    allow_degraded: bool = False


@dataclass(frozen=True)
class RetrievedHit:
    hit: SearchHit
    rank: int  # 1-based final position in the response ordering (offset applied)
    fused_score: float | None
    lexical_rank: int | None
    lexical_score: float | None
    vector_rank: int | None
    vector_score: float | None
    sections_in_candidates: int  # >1 only when collapsed to documents


@dataclass(frozen=True)
class Degraded:
    requested: str
    served: str
    reason: str


@dataclass
class Retrieval:
    mode_requested: str
    mode_served: str
    unit: str
    hits: list[RetrievedHit]
    total: int
    total_relation: Literal["eq", "gte", "candidates"]
    index_name: str
    index_schema_version: int
    candidate_counts: dict[str, int]
    timings_ms: dict[str, float]
    engine_took_ms: dict[str, int]
    degraded: Degraded | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class Candidates:
    """Raw, UNVERIFIED engine candidates per arm, in engine order. Never a response by itself."""

    mode_requested: str
    mode_served: str
    arms: dict[str, list[SearchHit]]  # "lexical" and/or "vector"
    degraded: Degraded | None
    notes: list[str]
    timings_ms: dict[str, float]


def parent_key(hit: SearchHit) -> str:
    return hit.parent_id or hit.source_id  # an issue is its own document


class RetrievalService:
    def __init__(self, backend: SearchBackend, embedders: EmbedderProvider) -> None:
        self._backend = backend
        self._embedders = embedders

    # ---------------------------------------------------------------- public entry point
    def retrieve(self, req: RetrievalRequest) -> Retrieval:
        started = time.perf_counter()
        if req.mode in SEMANTIC_MODES:
            try:
                return self._semantic(req, started)
            except _SemanticFailure as exc:
                if not req.allow_degraded:
                    raise SemanticUnavailable(exc.code) from None
                log.warning("semantic mode degraded to lexical", extra={"reason": exc.code})
                out = self._lexical(req, "bm25", started)
                out.mode_requested = req.mode
                out.degraded = Degraded(req.mode, "bm25", exc.code)
                return out
        return self._lexical(req, req.mode, started)

    # ---------------------------------------------------------------- candidates (online path)
    def collect(self, req: RetrievalRequest, scope: SearchScope) -> Candidates:
        """Unverified candidates from the engine, prefiltered to ``scope``. No slicing/ranking.

        Online retrieval must verify candidates against the authority *before* fusing, collapsing
        or paginating, so this returns each arm's full candidate list and nothing else.
        """
        timings: dict[str, float] = {}
        notes: list[str] = []
        depth = req.depth

        def lexical(variant: Literal["standard", "ident"]) -> list[SearchHit]:
            t = time.perf_counter()
            page = self._backend.search_public(
                PublicSearchQuery(
                    text=req.text, limit=depth, offset=0, repo=req.repo, state=req.state,
                    source_type=req.source_type, lexical_variant=variant, scope=scope,
                )
            )  # fmt: skip
            timings["lexical"] = _ms(t)
            return list(page.hits)

        if req.mode not in SEMANTIC_MODES:
            variant: Literal["standard", "ident"] = (
                "ident" if req.mode == "bm25_ident" else "standard"
            )
            return Candidates(
                req.mode, req.mode, {"lexical": lexical(variant)}, None, notes, timings
            )
        try:
            embedder = self._embedders.get()
            t = time.perf_counter()
            q = embedder.embed_query(req.text)
            timings["embed"] = _ms(t)
            if q.truncated:
                notes.append("query_truncated_to_model_limit")
            t = time.perf_counter()
            vpage = self._backend.search_public_vector(
                PublicVectorQuery(
                    vector=tuple(float(x) for x in q.vector), model_key=embedder.model_key,
                    depth=depth, repo=req.repo, state=req.state, source_type=req.source_type,
                    scope=scope,
                )
            )  # fmt: skip
            timings["vector"] = _ms(t)
        except (ModelUnavailable, EmbeddingError, ModelMismatch, VectorSearchUnavailable) as exc:
            if isinstance(exc, ModelUnavailable):
                code = "embedder_unavailable"
            elif isinstance(exc, ModelMismatch):
                code = "index_model_mismatch"
            elif isinstance(exc, VectorSearchUnavailable):
                code = "index_has_no_vectors"
            else:
                code = "embedding_failed"
            if not req.allow_degraded:
                raise SemanticUnavailable(code) from None
            log.warning("semantic mode degraded to lexical", extra={"reason": code})
            return Candidates(
                req.mode, "bm25", {"lexical": lexical("standard")},
                Degraded(req.mode, "bm25", code), notes, timings,
            )  # fmt: skip
        arms = {"vector": list(vpage.hits)}
        if req.mode == "hybrid":
            arms["lexical"] = lexical("standard")
        return Candidates(req.mode, req.mode, arms, None, notes, timings)

    # ---------------------------------------------------------------- lexical
    def _lexical(self, req: RetrievalRequest, mode: str, started: float) -> Retrieval:
        variant: Literal["standard", "ident"] = "ident" if mode == "bm25_ident" else "standard"
        timings: dict[str, float] = {}
        if req.unit == "section":
            t = time.perf_counter()
            page = self._backend.search_public(
                PublicSearchQuery(
                    text=req.text, limit=req.limit, offset=req.offset, repo=req.repo,
                    state=req.state, source_type=req.source_type, lexical_variant=variant,
                )
            )  # fmt: skip
            timings["lexical"] = _ms(t)
            hits = [
                RetrievedHit(
                    h, req.offset + i + 1, None, req.offset + i + 1, h.score, None, None, 1
                )
                for i, h in enumerate(page.hits)
            ]
            timings["total"] = _ms(started)
            return Retrieval(
                mode, mode, "section", hits, page.total,
                "gte" if page.total_relation == "gte" else "eq",
                page.index_name, page.index_schema_version,
                {"lexical": len(page.hits)}, timings, {"lexical": page.took_ms},
            )  # fmt: skip
        t = time.perf_counter()
        page = self._backend.search_public(
            PublicSearchQuery(
                text=req.text, limit=req.depth, offset=0, repo=req.repo, state=req.state,
                source_type=req.source_type, lexical_variant=variant,
            )
        )  # fmt: skip
        timings["lexical"] = _ms(t)
        ranked = [(h, parent_key(h)) for h in page.hits]
        collapsed = collapse_to_parents(ranked)
        window = collapsed[req.offset : req.offset + req.limit]
        lex_rank = {h.record_id: i + 1 for i, h in enumerate(page.hits)}
        hits = [
            RetrievedHit(h, req.offset + i + 1, None, lex_rank[h.record_id], h.score, None, None, n)
            for i, (h, _, n) in enumerate(window)
        ]
        timings["total"] = _ms(started)
        return Retrieval(
            mode, mode, "document", hits, len(collapsed), "candidates", page.index_name,
            page.index_schema_version, {"lexical": len(page.hits)}, timings,
            {"lexical": page.took_ms},
        )  # fmt: skip

    # ---------------------------------------------------------------- vector / hybrid
    def _semantic(self, req: RetrievalRequest, started: float) -> Retrieval:
        timings: dict[str, float] = {}
        notes: list[str] = []
        try:
            embedder = self._embedders.get()
            t = time.perf_counter()
            q = embedder.embed_query(req.text)
            timings["embed"] = _ms(t)
        except ModelUnavailable:
            raise _SemanticFailure("embedder_unavailable") from None
        except EmbeddingError:
            raise _SemanticFailure("embedding_failed") from None
        if q.truncated:
            notes.append("query_truncated_to_model_limit")
        engine: dict[str, int] = {}
        counts: dict[str, int] = {}
        depth = req.depth
        try:
            t = time.perf_counter()
            vpage = self._backend.search_public_vector(
                PublicVectorQuery(
                    vector=tuple(float(x) for x in q.vector), model_key=embedder.model_key,
                    depth=depth, repo=req.repo, state=req.state, source_type=req.source_type,
                )
            )  # fmt: skip
            timings["vector"] = _ms(t)
        except ModelMismatch:
            raise _SemanticFailure("index_model_mismatch") from None
        except VectorSearchUnavailable:
            raise _SemanticFailure("index_has_no_vectors") from None
        engine["vector"] = vpage.took_ms
        counts["vector"] = len(vpage.hits)
        by_id = {h.record_id: h for h in vpage.hits}
        vec_list = [(h.record_id, h.score) for h in vpage.hits]
        lex_list: list[tuple[str, float]] = []
        ordered: list[tuple[str, float | None, int | None, float | None, int | None, float | None]]
        if req.mode == "hybrid":
            t = time.perf_counter()
            lpage = self._backend.search_public(
                PublicSearchQuery(
                    text=req.text, limit=depth, offset=0, repo=req.repo, state=req.state,
                    source_type=req.source_type,
                )
            )  # fmt: skip
            timings["lexical"] = _ms(t)
            engine["lexical"] = lpage.took_ms
            counts["lexical"] = len(lpage.hits)
            for h in lpage.hits:
                by_id.setdefault(h.record_id, h)
            lex_list = [(h.record_id, h.score) for h in lpage.hits]
            t = time.perf_counter()
            fused = rrf({"lexical": lex_list, "vector": vec_list}, k=req.rrf_k)
            timings["fuse"] = _ms(t)
            ordered = [
                (
                    f.key, f.fused_score, f.ranks.get("lexical"), f.scores.get("lexical"),
                    f.ranks.get("vector"), f.scores.get("vector"),
                )
                for f in fused
            ]  # fmt: skip
        else:
            ordered = [
                (rid, None, None, None, i + 1, score) for i, (rid, score) in enumerate(vec_list)
            ]
        if req.unit == "document":
            keep = collapse_to_parents([(o, parent_key(by_id[o[0]])) for o in ordered])
            window = keep[req.offset : req.offset + req.limit]
            total = len(keep)
            picked = [(o, n) for o, _, n in window]
        else:
            total = len(ordered)
            picked = [(o, 1) for o in ordered[req.offset : req.offset + req.limit]]
        hits = [
            RetrievedHit(by_id[o[0]], req.offset + i + 1, o[1], o[2], o[3], o[4], o[5], n)
            for i, (o, n) in enumerate(picked)
        ]
        timings["total"] = _ms(started)
        return Retrieval(
            req.mode, req.mode, req.unit, hits, total, "candidates", vpage.index_name,
            vpage.index_schema_version, counts, timings, engine, None, notes,
        )  # fmt: skip


class _SemanticFailure(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _ms(since: float) -> float:
    return round((time.perf_counter() - since) * 1000, 2)
