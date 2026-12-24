"""Narrow retriever/indexer interface. OpenSearch is the Phase 1 implementation."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol

from contextforge.access.scope import PUBLIC_SCOPE, SearchScope
from contextforge.domain import StoredRecord


class BackendError(RuntimeError):
    """Search backend failed (message is safe to log; never contains credentials)."""

    log_safe = True  # fixed, reviewed messages only (see logging_setup.safe_exception_fields)


class BackendUnavailable(BackendError):
    pass


class BackendTimeout(BackendError):
    pass


class MappingDriftError(BackendError):
    pass


class ScopeViolation(BackendError):
    """The engine returned data outside the requested scope (index inconsistent or tampered).

    Fail closed: the whole response is refused rather than returning a filtered subset next to
    engine-reported totals, which would leak that restricted/other-corpus data exists.
    """


class ModelMismatch(BackendError):
    """The index was built for a different embedding model/dimension than the caller's.

    Vectors from different models live in different spaces; comparing them returns confident
    nonsense, so a vector query is refused outright rather than answered.
    """


class VectorSearchUnavailable(BackendError):
    """The serving index generation has no vector field (e.g. after a rollback to v2)."""


class IndexOutcome(StrEnum):
    INDEXED = "indexed"
    DUPLICATE = "duplicate"  # same version and hash already indexed (idempotent)
    STALE = "stale"  # index already holds a newer version; write rejected
    CONFLICT = "conflict"  # same version, different hash: never silently accepted
    ERROR = "error"


@dataclass(frozen=True)
class IndexItemResult:
    record_id: uuid.UUID
    version_seq: int
    outcome: IndexOutcome
    detail: str | None = None


@dataclass(frozen=True)
class PublicSearchQuery:
    """Everything a caller may influence. Corpus/visibility are *not* parameters on purpose."""

    text: str
    limit: int
    offset: int = 0
    repo: str | None = None
    state: str | None = None
    source_type: str | None = None
    # "standard" is the unchanged Phase 1 baseline. "ident" is a separately named, dev-only
    # experiment over the identifier-aware ``*.ident`` sub-fields; it is never the default.
    lexical_variant: Literal["standard", "ident"] = "standard"
    # Trusted, server-built (never request-derived). The default is the public corpus, which is
    # what the offline benchmark uses; online retrieval passes the verified scope explicitly.
    scope: SearchScope = PUBLIC_SCOPE


@dataclass(frozen=True)
class PublicVectorQuery:
    """k-NN query: same scope filters as the lexical query, a caller-supplied unit vector."""

    vector: tuple[float, ...]
    model_key: str  # must equal the model recorded in the index, or the query is refused
    depth: int
    repo: str | None = None
    state: str | None = None
    source_type: str | None = None
    scope: SearchScope = PUBLIC_SCOPE


@dataclass(frozen=True)
class VectorPayload:
    """A validated, current vector to project next to its record (derived data)."""

    model_key: str
    fingerprint: str
    vector: tuple[float, ...]


@dataclass(frozen=True)
class SearchHit:
    record_id: str
    source_id: str
    source_type: str
    repo: str | None
    title: str
    snippet_html: str  # HTML-escaped except <mark>…</mark> highlight tags
    score: float
    source_url: str
    source_updated_at: datetime | None
    indexed_at: datetime | None
    source_version: str
    version_seq: int
    repository_license_spdx: str
    repository_license_url: str
    attribution: str
    state: str | None
    labels: list[str]
    parent_id: str | None = None  # the document this section belongs to (docs only)
    path: str | None = None
    anchor: str | None = None
    rights_status: str | None = None
    content_license_spdx: str | None = None
    # Candidate identity claims from the index. UNTRUSTED: only ever compared against the
    # authority row in ``retrieval.verify``, never rendered to a client.
    content_hash: str = ""
    corpus_id: str = ""


@dataclass(frozen=True)
class SearchPage:
    hits: list[SearchHit]
    total: int
    total_relation: str  # "eq" | "gte" (lexical) | "candidates" (vector: k nearest, not a count)
    took_ms: int
    index_name: str
    index_schema_version: int


@dataclass(frozen=True)
class BackendHealth:
    ok: bool
    detail: str


class SearchBackend(Protocol):
    @property
    def supports_vectors(self) -> bool: ...
    @property
    def model_key(self) -> str | None: ...
    def ensure_index(self) -> None: ...
    def check_index(self) -> None: ...
    def index_records(
        self,
        records: Sequence[StoredRecord],
        vectors: Mapping[uuid.UUID, VectorPayload] | None = None,
    ) -> list[IndexItemResult]: ...
    def search_public(self, query: PublicSearchQuery) -> SearchPage: ...
    def search_public_vector(self, query: PublicVectorQuery) -> SearchPage: ...
    def vector_coverage(self) -> tuple[int, int]: ...
    def health(self) -> BackendHealth: ...
