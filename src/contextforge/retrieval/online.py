"""Online retrieval: engine candidates -> fresh authority verification -> ranking -> response.

This is the ONLY retrieval path the HTTP API uses (public search, sandbox search and both
Context API routes). The order of operations is the security contract:

1. build a trusted scope (the constant public scope, or a principal resolved from the authority);
2. collect candidates from the engine, prefiltered to that scope (BM25, vector, hybrid alike);
3. verify every candidate against ONE fresh authority snapshot (``retrieval.verify``);
4. only then fuse (RRF), collapse to documents, paginate and build evidence, over the verified
   candidates alone, with every client-visible field rendered from the authority row.

Because verification precedes fusion/slicing, ranks are dense over verified items (no gaps that
would hint at hidden candidates) and counts/pagination can never include a suppressed item.
There is no result cache and no unverified fallback.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from contextforge.access.policy import Principal
from contextforge.access.scope import PUBLIC_SCOPE, SearchScope
from contextforge.domain import StoredRecord
from contextforge.retrieval.fusion import collapse_to_parents, rrf
from contextforge.retrieval.service import (
    Candidates,
    Degraded,
    RetrievalRequest,
    RetrievalService,
)
from contextforge.retrieval.verify import Authority, Snapshot, Unauthenticated
from contextforge.search.backend import SearchHit

ScopeKind = Literal["public", "sandbox"]


@dataclass(frozen=True)
class VerifiedHit:
    """One result. ``record`` is the AUTHORITY row; the index hit supplied only ranking facts."""

    record: StoredRecord
    rank: int  # 1-based, dense over verified results (offset applied)
    fused_score: float | None
    lexical_rank: int | None  # positions among VERIFIED candidates of that arm
    lexical_score: float | None
    vector_rank: int | None
    vector_score: float | None
    sections_in_candidates: int  # verified sections of this document in the pool (>1: collapsed)


@dataclass
class VerifiedResult:
    scope: ScopeKind
    mode_requested: str
    mode_served: str
    unit: str
    hits: list[VerifiedHit]
    has_more: bool  # more verified results exist beyond this page, within the bounded pool
    # Verified candidates alone filled a candidate window (derived from verified data only; it
    # is never a function of hidden/denied/stale candidates). False is not a completeness promise.
    pool_bounded: bool
    verified_at: datetime  # database clock inside the verification snapshot
    principal: Principal | None
    degraded: Degraded | None
    notes: list[str]
    timings_ms: dict[str, float]
    suppressed: int  # internal only: never serialized into a response


def parent_of(rec: StoredRecord) -> str:
    return str(rec.draft.extra.get("parent_id") or rec.draft.source_id)


class VerifiedRetriever:
    def __init__(self, service: RetrievalService, gate: Authority) -> None:
        self._service = service
        self._gate = gate

    def search(self, req: RetrievalRequest, kind: ScopeKind, token: str | None) -> VerifiedResult:
        started = time.perf_counter()
        # 1. trusted scope. Public never reads identity; sandbox needs a valid session.
        if kind == "public":
            scope: SearchScope = PUBLIC_SCOPE
            token = None
        else:
            if token is None:
                raise Unauthenticated("no valid session")
            scope = SearchScope.for_principal(self._gate.resolve_session(token))
        # 2. candidates (engine prefiltered, raw hits re-validated against the scope)
        cands = self._service.collect(req, scope)
        # Every OCCURRENCE (one per arm) is verified, not one per ID: arms may carry different
        # claims for the same record (an index refresh between arms), and each is judged alone.
        occurrences = [h for arm in cands.arms.values() for h in arm]
        # 3. ONE fresh authority snapshot (a single batched read of the unique IDs)
        t = time.perf_counter()
        snap = self._gate.verify(scope, token, occurrences)
        verify_ms = round((time.perf_counter() - t) * 1000, 2)
        # 4. verified-only ranking
        hits, has_more, bounded = self._rank(req, cands, snap)
        timings = {**cands.timings_ms, "verify": verify_ms}
        timings["total"] = round((time.perf_counter() - started) * 1000, 2)
        return VerifiedResult(
            scope=kind,
            mode_requested=cands.mode_requested,
            mode_served=cands.mode_served,
            unit=req.unit,
            hits=hits,
            has_more=has_more,
            pool_bounded=bounded,
            verified_at=snap.verified_at,
            principal=snap.principal,
            degraded=cands.degraded,
            notes=cands.notes,
            timings_ms=timings,
            suppressed=snap.suppressed,
        )

    @staticmethod
    def _rank(
        req: RetrievalRequest, cands: Candidates, snap: Snapshot
    ) -> tuple[list[VerifiedHit], bool, bool]:
        # Verified arm lists: an occurrence is kept only if ITS OWN claim matches the authority
        # (and the record is authorized); everything else is dropped BEFORE positions are
        # assigned, so a stale arm contributes neither a rank nor a score nor an RRF term.
        arms: dict[str, list[tuple[str, float]]] = {}
        for name, hits in cands.arms.items():
            seen: set[str] = set()
            lst: list[tuple[str, float]] = []
            for h in hits:
                if h.record_id not in seen and snap.claim_ok(h):
                    seen.add(h.record_id)
                    lst.append((h.record_id, h.score))
            arms[name] = lst
        # Bounded-window disclosure derives ONLY from verified data: it is true when verified
        # candidates alone filled an arm's window. It never reflects how many hidden, stale or
        # denied candidates were offered. (False does NOT promise completeness: hidden candidates
        # can occupy window slots and push relevant verified documents out; see the report.)
        bounded = any(len(v) >= req.depth for v in arms.values())
        ranks: dict[str, dict[str, int]] = {
            n: {k: i + 1 for i, (k, _) in enumerate(v)} for n, v in arms.items()
        }
        scores: dict[str, dict[str, float]] = {n: dict(v) for n, v in arms.items()}
        fused: dict[str, float] = {}
        if cands.mode_served == "hybrid":
            ordered = rrf(arms, k=req.rrf_k)
            order = [f.key for f in ordered]
            fused = {f.key: f.fused_score for f in ordered}
        elif len(arms) != 1:  # pragma: no cover - collect() yields one arm outside hybrid
            raise AssertionError("unexpected arm set")
        else:
            (only,) = arms.values()
            order = [k for k, _ in only]
        if req.unit == "document":
            keep = collapse_to_parents([(k, parent_of(snap.records[k])) for k in order])
            items = [(k, n) for k, _, n in keep]
        else:
            items = [(k, 1) for k in order]
        window = items[req.offset : req.offset + req.limit]
        out = [
            VerifiedHit(
                snap.records[k],
                req.offset + i + 1,
                fused.get(k),
                ranks.get("lexical", {}).get(k),
                scores.get("lexical", {}).get(k),
                ranks.get("vector", {}).get(k),
                scores.get("vector", {}).get(k),
                n,
            )
            for i, (k, n) in enumerate(window)
        ]
        return out, len(items) > req.offset + req.limit, bounded


__all__ = ["ScopeKind", "SearchHit", "VerifiedHit", "VerifiedResult", "VerifiedRetriever"]
