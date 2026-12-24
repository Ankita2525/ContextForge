"""UNIT-TEST FAKES. Never import from application code.

``InMemorySearchBackend`` is a deliberately naive stand-in used only to test API behavior
(validation, shaping, error mapping). It is NOT BM25, its scores are meaningless, and it
must never be substituted for the real OpenSearch backend in any demo or integration test.
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

import numpy as np

from contextforge.access.policy import Principal, is_authorized
from contextforge.access.scope import SearchScope
from contextforge.domain import RecordDraft, SourceType, StoredRecord
from contextforge.retrieval.embeddings import EmbeddedText, passage_text
from contextforge.retrieval.verify import (
    AuthorityUnavailable,
    Snapshot,
    Unauthenticated,
    record_matches_candidate,
)
from contextforge.search.backend import (
    BackendError,
    BackendHealth,
    IndexItemResult,
    IndexOutcome,
    PublicSearchQuery,
    PublicVectorQuery,
    SearchHit,
    SearchPage,
    VectorPayload,
)

FIXTURE_MODEL_KEY = "FIXTURE-hash-embedder@test+r1"  # can never equal a real model key
_TOKEN = re.compile(r"[a-z0-9_]+")


class FixtureEmbedder:
    """UNIT/INTEGRATION-TEST ONLY deterministic embedder (hashed bag of words, 384-d, unit norm).

    It exists so tests can make controlled assertions about vector retrieval without model
    weights. It carries a ``FIXTURE`` model key that no real index/config can match, and nothing
    in ``src/`` can construct it: it is never used for a real query or benchmark.
    """

    dim = 384
    model_key = FIXTURE_MODEL_KEY

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        for tok in _TOKEN.findall(text.lower()):
            h = int.from_bytes(hashlib.sha256(tok.encode()).digest()[:8], "big")
            v[h % self.dim] += 1.0 if (h >> 63) == 0 else -1.0
        n = float(np.linalg.norm(v))
        if n == 0:
            v[0] = 1.0
            n = 1.0
        return v / n

    def embed_passages(self, texts: Sequence[str]) -> list[EmbeddedText]:
        return [EmbeddedText(self._vec(t), len(_TOKEN.findall(t)), False) for t in texts]

    def embed_query(self, text: str) -> EmbeddedText:
        return EmbeddedText(self._vec(text), len(_TOKEN.findall(text)), False)


def fixture_payloads(
    records: Sequence[StoredRecord], emb: FixtureEmbedder | None = None
) -> dict[uuid.UUID, VectorPayload]:
    from contextforge.retrieval.embeddings import input_fingerprint

    e = emb or FixtureEmbedder()
    out: dict[uuid.UUID, VectorPayload] = {}
    for r in records:
        if r.tombstoned:
            continue
        text = passage_text(r.draft.title, r.draft.content)
        vec = e.embed_passages([text])[0].vector
        out[r.record_id] = VectorPayload(
            e.model_key, input_fingerprint(e.model_key, text), tuple(float(x) for x in vec)
        )
    return out


_ = math


class InMemorySearchBackend:
    FAKE_NOTICE = "unit-test fake: not BM25, not for demos"
    supports_vectors = True
    model_key: str | None = FIXTURE_MODEL_KEY

    def __init__(self, hits: list[SearchHit] | None = None) -> None:
        self.hits = hits or []
        self.vector_hits: list[SearchHit] = []
        self.queries: list[PublicSearchQuery] = []
        self.vector_queries: list[PublicVectorQuery] = []
        self.raise_on_vector: Exception | None = None
        self.raise_on_search: Exception | None = None
        self.healthy = True

    def ensure_index(self) -> None:
        return None

    def check_index(self) -> None:
        if not self.healthy:
            raise BackendError("fake unhealthy")

    def index_records(
        self,
        records: Sequence[StoredRecord],
        vectors: Mapping[uuid.UUID, VectorPayload] | None = None,
    ) -> list[IndexItemResult]:
        return [IndexItemResult(r.record_id, r.version_seq, IndexOutcome.INDEXED) for r in records]

    def search_public(self, query: PublicSearchQuery) -> SearchPage:
        self.queries.append(query)
        if self.raise_on_search:
            raise self.raise_on_search
        hits = self.hits[query.offset : query.offset + query.limit]
        return SearchPage(hits, len(self.hits), "eq", 1, "fake-index-v1", 1)

    def search_public_vector(self, query: PublicVectorQuery) -> SearchPage:
        self.vector_queries.append(query)
        if self.raise_on_vector:
            raise self.raise_on_vector
        hits = self.vector_hits[: query.depth]
        return SearchPage(hits, len(hits), "candidates", 1, "fake-index-v3", 3)

    def vector_coverage(self) -> tuple[int, int]:
        return (len(self.vector_hits), len(self.hits))

    def health(self) -> BackendHealth:
        return BackendHealth(self.healthy, "fake")


def record_from_hit(hit: SearchHit, scope: SearchScope) -> StoredRecord:
    """Mirror a candidate hit into an authority record (the 'index agrees with authority' case)."""
    text = re.sub(r"</?mark>", "", hit.snippet_html)
    extra = {
        "repo": hit.repo, "state": hit.state, "labels": hit.labels, "parent_id": hit.parent_id,
        "path": hit.path, "anchor": hit.anchor, "rights_status": hit.rights_status,
        "content_license_spdx": hit.content_license_spdx,
    }  # fmt: skip
    draft = RecordDraft(
        source_id=hit.source_id,
        source_key="github:fastapi/fastapi",
        source_type=SourceType(hit.source_type),
        source_url=hit.source_url,
        title=hit.title,
        content=text,
        source_updated_at=hit.source_updated_at or datetime(2026, 1, 1, tzinfo=UTC),
        source_version=hit.source_version,
        repository_license_spdx=hit.repository_license_spdx,
        repository_license_url=hit.repository_license_url,
        attribution=hit.attribution,
        extra={k: v for k, v in extra.items() if v is not None},
    )
    return StoredRecord(
        record_id=uuid.UUID(hit.record_id),
        draft=draft,
        content_hash=hit.content_hash,
        version_seq=hit.version_seq,
        ingested_at=datetime(2026, 1, 1, tzinfo=UTC),
        indexed_at=hit.indexed_at,
        indexed_version_seq=hit.version_seq,
    )


class FakeAuthority:
    """UNIT-TEST FAKE of the authority gate. It reuses the production policy and consistency
    functions but NOT the PostgreSQL snapshot code: that is exercised only by the real
    integration tests. By default a candidate is mirrored into an agreeing public record;
    tests override ``records``/``deleted``/``down`` to create disagreement or an outage."""

    FAKE_NOTICE = "unit-test fake: no database, no snapshot semantics"

    def __init__(self, sessions: dict[str, Principal] | None = None) -> None:
        self.sessions = dict(sessions or {})
        self.records: dict[str, StoredRecord] = {}
        self.deleted: set[str] = set()
        self.down: Exception | None = None
        self.resolved: list[str] = []
        self.verified: list[tuple[SearchScope, list[str]]] = []

    def resolve_session(self, token: str) -> Principal:
        if self.down:
            raise self.down
        self.resolved.append(token)
        p = self.sessions.get(token)
        if p is None:
            raise Unauthenticated("no valid session")
        return p

    def verify(self, scope: SearchScope, token: str | None, candidates):  # type: ignore[no-untyped-def]
        if self.down:
            raise self.down
        hits = list(candidates)
        self.verified.append((scope, [h.record_id for h in hits]))
        principal = None
        if scope.tenant_scoped:
            principal = self.sessions.get(token or "")
            if principal is None or principal.tenant_id != scope.corpus_id:
                raise Unauthenticated("no valid session")
        authorized: dict[str, StoredRecord] = {}
        for h in hits:
            if h.record_id in self.deleted:
                continue
            rec = self.records.get(h.record_id) or (
                record_from_hit(h, scope) if not scope.tenant_scoped else None
            )
            if rec and is_authorized(rec, principal):
                authorized.setdefault(h.record_id, rec)
        accepted = {
            h.record_id: authorized[h.record_id]
            for h in hits
            if h.record_id in authorized
            and record_matches_candidate(authorized[h.record_id], h, scope)
        }
        return Snapshot(
            datetime(2026, 1, 3, tzinfo=UTC), principal, authorized, accepted,
            len({h.record_id for h in hits}) - len(accepted), scope,
        )  # fmt: skip


__all__ = ["AuthorityUnavailable"]
