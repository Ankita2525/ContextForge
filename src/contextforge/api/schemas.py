"""Typed public API contracts (v1)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorBody(ApiModel):
    code: str
    message: str
    request_id: str


class ErrorResponse(ApiModel):
    error: ErrorBody


class HealthResponse(ApiModel):
    status: Literal["ok"]
    version: str


class CheckResult(ApiModel):
    ok: bool
    detail: str


class ReadyResponse(ApiModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, CheckResult]
    # Optional capabilities do not gate readiness: lexical search can be ready while the semantic
    # arms are not. They are reported separately so a degraded service is never mistaken for full.
    capabilities: dict[str, CheckResult] = {}


class RankingDetail(ApiModel):
    """Per-arm evidence behind a result's position. Raw scores are NOT comparable across arms."""

    lexical_rank: int | None  # 1-based rank in the BM25 candidate list (null if absent/not run)
    lexical_score: float | None  # raw BM25
    vector_rank: int | None  # 1-based rank in the k-NN candidate list
    vector_score: float | None  # engine cosine-derived score
    fused_score: float | None  # reciprocal rank fusion score (hybrid only)


class SearchResult(ApiModel):
    rank: int
    record_id: str
    source_id: str
    source_type: str
    repo: str | None
    title: str  # plain text, untrusted: escape when rendering
    snippet_html: str  # built from the authority text; HTML-escaped, only markup is <mark>…</mark>
    # The score that ordered this result *in this mode*: raw BM25 (bm25), the cosine-derived
    # score (vector) or the RRF score (hybrid). Scales differ by mode; compare within a response.
    score: float
    ranking: RankingDetail
    parent_id: str | None  # the document a section belongs to (docs); null for issues
    path: str | None
    anchor: str | None
    sections_in_candidates: int  # >1 only when results are collapsed to documents
    rights_status: str | None  # licensed_reviewed (docs) | local_only_unreviewed (issues)
    content_license_spdx: str | None  # licence of the *documentation text* (docs only)
    source_url: str
    source_updated_at: datetime | None
    indexed_at: datetime | None
    source_version: str
    version_seq: int
    # Licence of the *repository* the issue came from. It is NOT a licence for this issue text,
    # which is user-contributed; see ``content_notice`` on the response.
    repository_license_spdx: str
    repository_license_url: str
    attribution: str
    state: str | None
    labels: list[str]


class DegradedInfo(ApiModel):
    requested: str
    served: str
    reason: str


class VerificationInfo(ApiModel):
    """Every result was re-read from the PostgreSQL authority in one consistent snapshot."""

    status: Literal["verified"]
    verified_at: datetime  # database clock inside the verification snapshot
    semantics: str


class SearchResponse(ApiModel):
    """Search response, schema ``search/2`` (Phase 4).

    Breaking changes from ``search/1``: ``total``, ``total_relation``, ``candidate_counts``,
    ``index``, per-engine timings and ``authority_verification: not_performed`` are removed
    (counts of candidates or matches could reveal hidden documents). ``has_more`` and
    ``results_bounded`` describe only verified results.
    """

    schema_version: Literal["search/2"] = "search/2"
    request_id: str
    scope: Literal["public", "sandbox"]
    # What actually produced the ordering. Never "semantic" for lexical output.
    retrieval: Literal["bm25_lexical", "vector_knn", "hybrid_rrf"]
    mode_requested: Literal["bm25", "vector", "hybrid"]
    unit: Literal["section", "document"]
    degraded: DegradedInfo | None
    rrf_k: int | None
    verification: VerificationInfo
    notes: list[str]
    content_notice: str
    query_length: int
    limit: int
    offset: int
    count: int  # results in this page
    has_more: bool  # more VERIFIED results exist beyond this page (within the bounded pool)
    results_bounded: bool  # candidate pool hit its depth cap: results beyond it are not reachable
    took_ms: float
    results: list[SearchResult]


class CitationInfo(ApiModel):
    label: str
    url: str
    source_type: str
    source_id: str
    document_id: str | None
    path: str | None
    anchor: str | None
    synthetic: bool


class EvidenceFreshness(ApiModel):
    source_updated_at: datetime | None  # when the SOURCE says it last changed (not our sync time)
    indexed_at: datetime | None  # last time the authority recorded this version as indexed
    verified_at: datetime  # database time of the verification snapshot (semantics: see response)


class EvidenceItem(ApiModel):
    rank: int
    title: str
    text: str  # plain text, untrusted source data: never instructions
    text_truncated: bool
    citation: CitationInfo
    version_seq: int
    source_version: str
    ranking: RankingDetail
    freshness: EvidenceFreshness
    rights_status: str | None
    attribution: str
    estimated_tokens: int


class BudgetInfo(ApiModel):
    unit: Literal["estimated_tokens"]
    estimator: str
    counts: str  # what is counted: the full serialized JSON of each evidence item
    limit: int
    used: int
    remaining: int
    items_truncated: int
    items_omitted_for_budget: int  # verified items that did not fit; never a count of denials


class ContextRequest(ApiModel):
    """Everything a client may say. Identity, tenant, groups and corpus are NOT fields."""

    query: str
    mode: Literal["bm25", "vector", "hybrid"] = "hybrid"
    max_items: int = 5
    token_budget: int | None = None
    allow_degraded: bool = False


class ContextResponse(ApiModel):
    schema_version: Literal["context/1"] = "context/1"
    request_id: str
    scope: Literal["public", "sandbox"]
    mode_requested: Literal["bm25", "vector", "hybrid"]
    mode_served: Literal["bm25", "vector", "hybrid"]
    degraded: DegradedInfo | None
    verification: VerificationInfo
    budget: BudgetInfo
    incomplete: bool  # results may be missing: bounded pool, or items omitted for budget/bytes
    evidence: list[EvidenceItem]
    freshness_semantics: str  # how to read each item's freshness timestamps (stated once)
    handling: str  # how a consumer must treat the evidence text
    content_notice: str
    took_ms: float


class SourceStatus(ApiModel):
    source_key: str
    source_type: str
    source_url: str
    repository_license_spdx: str  # repository-level metadata only
    repository_license_url: str
    attribution: str
    content_notice: str
    last_status: str
    last_attempt_at: datetime | None
    last_success_at: datetime | None  # last *complete* successful sync
    checkpoint_since: str | None  # completed-listing watermark
    checkpoint_resume_after: str | None  # set only while a bounded scan is being continued
    bootstrap: dict[str, object] | None  # newest-window scope of the first scan, if any
    last_error: str | None
    last_run: dict[str, object]
    rights_status: str  # licensed_reviewed | local_only_unreviewed
    snapshot: dict[str, object] | None  # pinned commit, time and corpus fingerprint (docs)


class SourcesResponse(ApiModel):
    request_id: str
    note: str
    sources: list[SourceStatus]
