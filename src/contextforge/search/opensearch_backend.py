"""OpenSearch implementation of ``SearchBackend``: BM25 lexical search + versioned indexing.

Writes use *external* versioning with ``version = version_seq`` so the index itself refuses
older versions. Reads are always filtered to the public, active corpus.
"""

from __future__ import annotations

import logging
import math
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, TypeVar

from opensearchpy import OpenSearch
from opensearchpy import exceptions as osx

from contextforge.access.scope import PUBLIC_SCOPE, SearchScope
from contextforge.config import Settings
from contextforge.domain import PUBLIC_CORPUS_ID, StoredRecord, Visibility
from contextforge.search.backend import (
    BackendError,
    BackendHealth,
    BackendTimeout,
    BackendUnavailable,
    IndexItemResult,
    IndexOutcome,
    MappingDriftError,
    ModelMismatch,
    PublicSearchQuery,
    PublicVectorQuery,
    ScopeViolation,
    SearchHit,
    SearchPage,
    VectorPayload,
    VectorSearchUnavailable,
)
from contextforge.search.mapping import (
    EMBEDDING_DIM,
    INDEX_SCHEMA_VERSION,
    SUPPORTED_INDEX_VERSIONS,
    index_body,
    mapping_drift,
    settings_drift,
    to_document,
)

log = logging.getLogger("contextforge.search")

T = TypeVar("T")
BULK_CHUNK = 100
SNIPPET_FALLBACK_CHARS = 240
HIGHLIGHT_FRAGMENT_CHARS = 220


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def scope_filters(
    repo: str | None,
    state: str | None,
    source_type: str | None,
    scope: SearchScope = PUBLIC_SCOPE,
) -> list[dict[str, Any]]:
    """The one place the eligibility prefilters are built; every retrieval arm uses it.

    The scope is server-built (``SearchScope``), never request-derived; optional filters only
    ever narrow. Public scope: the reserved corpus, public visibility, active (unchanged since
    Phase 1, so the offline benchmark queries are identical). Tenant scope: the principal's own
    corpus, active, and either tenant-visible or restricted with a matching ACL principal.
    This is a candidate *prefilter*: the authoritative decision is re-made from PostgreSQL.
    """
    if not scope.tenant_scoped:
        filters: list[dict[str, Any]] = [
            {"term": {"corpus_id": PUBLIC_CORPUS_ID}},
            {"term": {"visibility": Visibility.PUBLIC.value}},
            {"term": {"tombstoned": False}},
        ]
    else:
        filters = [
            {"term": {"corpus_id": scope.corpus_id}},
            {"term": {"tombstoned": False}},
            {
                "bool": {
                    "should": [
                        {"term": {"visibility": Visibility.TENANT.value}},
                        {
                            "bool": {
                                "filter": [
                                    {"term": {"visibility": Visibility.RESTRICTED.value}},
                                    {"terms": {"acl_principals": list(scope.acl_principals)}},
                                ]
                            }
                        },
                    ],
                    "minimum_should_match": 1,
                }
            },
        ]
    if repo:
        filters.append({"term": {"repo": repo}})
    if state:
        filters.append({"term": {"state": state}})
    if source_type:
        filters.append({"term": {"source_type": source_type}})
    return filters


_HIGHLIGHT = {
    "encoder": "html",  # escape source text; only our own <mark> tags are markup
    "pre_tags": ["<mark>"],
    "post_tags": ["</mark>"],
    "fields": {
        "content": {"fragment_size": HIGHLIGHT_FRAGMENT_CHARS, "number_of_fragments": 1},
        "title": {"number_of_fragments": 0},
    },
}
_NO_VECTORS_IN_SOURCE = {"excludes": ["embedding"]}  # raw vectors are never returned or logged


def build_public_query(q: PublicSearchQuery, timeout_ms: int) -> dict[str, Any]:
    """The single place the public lexical query DSL is built.

    ``multi_match`` does not parse query-string operators, so user text cannot inject syntax.
    The ``standard`` variant is the unchanged Phase 1 baseline.
    """
    fields = ["title^2", "content"]
    if q.lexical_variant == "ident":
        fields = ["title.ident^2", "content.ident"]
    return {
        "from": q.offset,
        "size": q.limit,
        "timeout": f"{timeout_ms}ms",
        "track_total_hits": 10000,
        "_source": _NO_VECTORS_IN_SOURCE,
        "query": {
            "bool": {
                "must": [
                    {
                        "multi_match": {
                            "query": q.text,
                            "fields": fields,
                            "type": "best_fields",
                            "operator": "or",
                        }
                    }
                ],
                "filter": scope_filters(q.repo, q.state, q.source_type, q.scope),
            }
        },
        "sort": [{"_score": "desc"}, {"record_id": "asc"}],  # deterministic tie-break
        "highlight": _HIGHLIGHT,
    }


def build_vector_query(q: PublicVectorQuery, timeout_ms: int) -> dict[str, Any]:
    """k-NN over ``embedding`` with the same final filters applied *inside* the ANN search.

    The lucene engine applies ``filter`` during graph traversal (efficient filtering), so the
    ``k`` returned are the k nearest *eligible* documents, not k nearest then post-filtered.
    """
    return {
        "from": 0,
        "size": q.depth,
        "timeout": f"{timeout_ms}ms",
        "track_total_hits": False,
        "_source": _NO_VECTORS_IN_SOURCE,
        "query": {
            "knn": {
                "embedding": {
                    "vector": list(q.vector),
                    "k": q.depth,
                    "filter": {
                        "bool": {"filter": scope_filters(q.repo, q.state, q.source_type, q.scope)}
                    },
                }
            }
        },
        "sort": [{"_score": "desc"}, {"record_id": "asc"}],
    }


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _in_scope(src: dict[str, Any], scope: SearchScope) -> bool:
    """Defensive re-check of a raw hit's own claims against the requested scope (I1).

    It trusts nothing: a hit that does not satisfy the scope the query asked for means the index
    (or a filter) is wrong, so the whole response is refused. This is a second line of defence;
    the authority re-checks everything again.
    """
    if src.get("tombstoned") is not False:
        return False
    acl = src.get("acl_principals") or []
    if not scope.tenant_scoped:
        return (
            src.get("corpus_id") == PUBLIC_CORPUS_ID
            and src.get("visibility") == Visibility.PUBLIC.value
            and not acl
        )
    if src.get("corpus_id") != scope.corpus_id or scope.corpus_id == PUBLIC_CORPUS_ID:
        return False
    vis = src.get("visibility")
    if vis == Visibility.TENANT.value:
        return not acl
    if vis == Visibility.RESTRICTED.value:
        return bool(set(acl) & set(scope.acl_principals))
    return False


def parse_hit(raw: dict[str, Any], scope: SearchScope = PUBLIC_SCOPE) -> SearchHit:
    """Convert a raw hit.

    Raises ``ScopeViolation`` if the hit is outside ``scope`` (I1) and ``BackendError``
    if it is malformed. Neither message contains anything from the offending document.
    """
    src = raw.get("_source")
    if not isinstance(src, dict):
        raise BackendError("search hit has no source document")
    if not _in_scope(src, scope):
        raise ScopeViolation("search backend returned a document outside the requested scope")
    try:
        return _to_hit(raw, src)
    except (KeyError, TypeError, ValueError):
        raise BackendError("search hit is malformed") from None


def _to_hit(raw: dict[str, Any], src: dict[str, Any]) -> SearchHit:
    hl = raw.get("highlight") or {}
    content = src.get("content") or ""
    if hl.get("content"):
        snippet = hl["content"][0]
    elif hl.get("title") and not content:
        snippet = hl["title"][0]
    else:
        snippet = _escape(content[:SNIPPET_FALLBACK_CHARS])
    return SearchHit(
        record_id=str(src["record_id"]),
        source_id=str(src["source_id"]),
        source_type=str(src["source_type"]),
        repo=src.get("repo"),
        title=str(src.get("title") or ""),
        snippet_html=snippet,
        score=float(raw.get("_score") or 0.0),
        source_url=str(src["source_url"]),
        source_updated_at=_parse_dt(src.get("source_updated_at")),
        indexed_at=_parse_dt(src.get("indexed_at")),
        source_version=str(src["source_version"]),
        version_seq=int(src["version_seq"]),
        repository_license_spdx=str(src["repository_license_spdx"]),
        repository_license_url=str(src["repository_license_url"]),
        attribution=str(src["attribution"]),
        state=src.get("state"),
        labels=list(src.get("labels") or []),
        parent_id=_opt_str(src.get("parent_id")),
        path=_opt_str(src.get("path")),
        anchor=_opt_str(src.get("anchor")),
        rights_status=_opt_str(src.get("rights_status")),
        content_license_spdx=_opt_str(src.get("content_license_spdx")),
        content_hash=str(src.get("content_hash") or ""),
        corpus_id=str(src.get("corpus_id") or ""),
    )


def _opt_str(value: Any) -> str | None:
    return None if value is None else str(value)


def endpoint_clients(settings: Settings) -> list[OpenSearch]:
    """One single-host client per configured endpoint (no retries, no failover): used only to ask
    each endpoint which cluster it belongs to, never for serving."""
    auth = None
    if settings.opensearch_username and settings.opensearch_password:
        auth = (settings.opensearch_username, settings.opensearch_password.get_secret_value())
    return [
        OpenSearch(
            hosts=[url],
            http_auth=auth,
            verify_certs=settings.opensearch_verify_certs,
            ca_certs=str(settings.opensearch_ca_certs) if settings.opensearch_ca_certs else None,
            timeout=min(settings.opensearch_timeout_s, 3.0),
            max_retries=0,
        )
        for url in settings.all_opensearch_urls()
    ]


class OpenSearchBackend:
    """One backend instance is bound to one index *generation* (schema version).

    ``index_name`` is the physical index this instance writes to and expects the alias to
    resolve to; searches go through the alias. ``model_key`` is the embedding model this
    process will query with; vector queries are refused unless the index was built for it.
    """

    def __init__(
        self,
        client: OpenSearch,
        alias: str,
        search_timeout_ms: int = 3000,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        schema_version: int = INDEX_SCHEMA_VERSION,
        model_key: str | None = None,
        generation: int = 1,
        shards: int = 1,
        replicas: int = 0,
    ) -> None:
        if schema_version not in SUPPORTED_INDEX_VERSIONS:
            raise ValueError(f"unsupported index schema version {schema_version}")
        self._client = client
        self.alias = alias
        self.schema_version = schema_version
        self.model_key = model_key
        if generation < 1:
            raise ValueError("generation must be >= 1")
        self.generation = generation
        # Generation 1 keeps the historical name. A repair rebuild (same schema version, new
        # physical index) is generation N: `<alias>-v3-gN`, so a same-version defect never has to
        # be "fixed" by an external-version write that the engine would refuse.
        suffix = "" if generation == 1 else f"-g{generation}"
        self.index_name = f"{alias}-v{schema_version}{suffix}"
        self._timeout_ms = search_timeout_ms
        self.shards = shards
        self.replicas = replicas
        self._clock = clock
        self._vector_ok_until = 0.0

    @classmethod
    def from_settings(
        cls, settings: Settings, *, model_key: str | None = None
    ) -> OpenSearchBackend:
        auth = None
        if settings.opensearch_username and settings.opensearch_password:
            auth = (settings.opensearch_username, settings.opensearch_password.get_secret_value())
        client = OpenSearch(
            hosts=settings.all_opensearch_urls(),
            http_auth=auth,
            verify_certs=settings.opensearch_verify_certs,
            ca_certs=str(settings.opensearch_ca_certs) if settings.opensearch_ca_certs else None,
            timeout=settings.opensearch_timeout_s,
            # With several endpoints a failed node is marked dead and the request is retried on
            # another one (bounded); with a single endpoint behaviour is unchanged.
            max_retries=2 if len(settings.all_opensearch_urls()) > 1 else 1,
            retry_on_timeout=len(settings.all_opensearch_urls()) > 1,
        )
        return cls(
            client,
            settings.opensearch_alias,
            settings.search_timeout_ms,
            schema_version=settings.index_schema_version,
            model_key=model_key,
            generation=settings.index_generation,
            shards=settings.index_shards,
            replicas=settings.index_replicas,
        )

    @property
    def client(self) -> OpenSearch:
        return self._client

    @property
    def supports_vectors(self) -> bool:
        return self.schema_version >= 3

    # ------------------------------------------------------------------ error mapping
    def _call(self, fn: Callable[[], T], passthrough: tuple[type[Exception], ...] = ()) -> T:
        try:
            return fn()
        except passthrough:
            raise
        except osx.ConnectionTimeout:
            raise BackendTimeout("search backend timed out") from None
        except osx.ConnectionError:
            raise BackendUnavailable("search backend is unreachable") from None
        except osx.AuthenticationException:
            raise BackendError("search backend rejected the configured credentials") from None
        except osx.NotFoundError:
            raise BackendError(
                "search index or alias not found; run `contextforge index create`"
            ) from None
        except osx.TransportError as exc:
            raise BackendError(f"search backend error (HTTP {exc.status_code})") from None

    # ------------------------------------------------------------------ index lifecycle
    def ensure_index(self) -> None:
        """Create the versioned index + alias if missing; otherwise verify there is no drift."""
        exists = self._call(lambda: bool(self._client.indices.exists(index=self.index_name)))
        if not exists:
            body = {
                **index_body(self.schema_version, self.model_key, self.shards, self.replicas),
                "aliases": {self.alias: {}},
            }
            try:
                self._call(
                    lambda: self._client.indices.create(index=self.index_name, body=body),
                    passthrough=(osx.RequestError,),
                )
                log.info("created index", extra={"index": self.index_name, "alias": self.alias})
            except osx.RequestError as exc:
                if getattr(exc, "error", "") != "resource_already_exists_exception":
                    raise BackendError("index creation was rejected") from None
        self.check_index()

    def create_generation(self) -> bool:
        """Create this generation's physical index WITHOUT the alias (rebuild target).

        Returns True if it was created now. An existing index is only reused after a drift
        check, so a half-built or foreign index is never written into blindly.
        """
        exists = self._call(lambda: bool(self._client.indices.exists(index=self.index_name)))
        if exists:
            self.check_generation()
            return False
        body = index_body(self.schema_version, self.model_key, self.shards, self.replicas)
        try:
            self._call(
                lambda: self._client.indices.create(index=self.index_name, body=body),
                passthrough=(osx.RequestError,),
            )
        except osx.RequestError:
            raise BackendError("index creation was rejected") from None
        self.check_generation()
        return True

    def _generation_problems(self, index: str) -> list[str]:
        mappings = self._call(lambda: self._client.indices.get_mapping(index=index))
        problems = mapping_drift(mappings[index].get("mappings", {}), self.schema_version)
        if self.supports_vectors:
            meta = (mappings[index].get("mappings", {}).get("_meta") or {}).get("embedding") or {}
            if meta.get("dimension") != EMBEDDING_DIM:
                problems.append(f"embedding dimension is {meta.get('dimension')!r}")
            if self.model_key is not None and meta.get("model_key") != self.model_key:
                problems.append("embedding model_key differs from this process's model")
            settings = self._call(lambda: self._client.indices.get_settings(index=index))
            problems += settings_drift(settings[index].get("settings", {}), self.schema_version)
        return problems

    def check_generation(self) -> None:
        """Read-only: this generation's physical index exists and has no drift (alias ignored)."""
        problems = self._generation_problems(self.index_name)
        if problems:
            raise MappingDriftError("mapping drift: " + "; ".join(problems[:10]))

    def check_index(self) -> None:
        """Read-only: the alias must resolve to exactly the expected index with no drift."""
        try:
            mappings = self._call(
                lambda: self._client.indices.get_mapping(index=self.alias),
                passthrough=(osx.NotFoundError,),
            )
        except osx.NotFoundError:
            raise BackendError("search alias not found; run `contextforge index create`") from None
        if set(mappings) != {self.index_name}:
            raise MappingDriftError(
                f"alias {self.alias!r} resolves to {sorted(mappings)}, "
                f"expected [{self.index_name!r}]"
            )
        problems = self._generation_problems(self.index_name)
        if problems:
            raise MappingDriftError("mapping drift: " + "; ".join(problems[:10]))

    def health(self) -> BackendHealth:
        try:
            # NB: opensearch-py treats a `timeout` query param as the *client* request timeout and
            # rejects strings like "2s"; `request_timeout` (seconds) is the correct knob.
            h = self._call(lambda: self._client.cluster.health(params={"request_timeout": 2}))
            status = h.get("status")
            if status not in {"green", "yellow"}:
                return BackendHealth(False, f"cluster status {status}")
            self.check_index()
            return BackendHealth(True, f"cluster {status}, index ok")
        except BackendError as exc:
            return BackendHealth(False, str(exc))
        except osx.OpenSearchException:
            return BackendHealth(False, "search backend check failed")

    # ------------------------------------------------------------------ indexing
    def index_records(
        self,
        records: Sequence[StoredRecord],
        vectors: Mapping[uuid.UUID, VectorPayload] | None = None,
    ) -> list[IndexItemResult]:
        results: list[IndexItemResult] = []
        for i in range(0, len(records), BULK_CHUNK):
            results.extend(self._bulk(records[i : i + BULK_CHUNK], vectors or {}))
        return results

    def _bulk(
        self, chunk: Sequence[StoredRecord], vectors: Mapping[uuid.UUID, VectorPayload]
    ) -> list[IndexItemResult]:
        now = self._clock().isoformat()
        ops: list[dict[str, Any]] = []
        for r in chunk:
            vp = vectors.get(r.record_id) if self.supports_vectors else None
            if vp is not None and (
                vp.model_key != self.model_key or len(vp.vector) != EMBEDDING_DIM
            ):
                raise ModelMismatch("vector does not belong to this index's embedding model")
            doc = to_document(
                r,
                version=self.schema_version,
                embedding=list(vp.vector) if vp else None,
                embedding_model=vp.model_key if vp else None,
                embedding_fingerprint=vp.fingerprint if vp else None,
            )
            doc["indexed_at"] = now
            ops.append(
                {
                    "index": {
                        "_index": self.index_name,
                        "_id": str(r.record_id),
                        "version": r.version_seq,
                        "version_type": "external",
                    }
                }
            )
            ops.append(doc)
        resp = self._call(lambda: self._client.bulk(body=ops))
        items = resp.get("items", [])
        if len(items) != len(chunk):
            raise BackendError("bulk response did not match the request")
        out: list[IndexItemResult] = []
        conflicts: list[StoredRecord] = []
        for rec, item in zip(chunk, items, strict=True):
            status = int(item.get("index", {}).get("status", 0))
            if status in (200, 201):
                out.append(IndexItemResult(rec.record_id, rec.version_seq, IndexOutcome.INDEXED))
            elif status == 409:
                conflicts.append(rec)
            else:
                reason = (item.get("index", {}).get("error") or {}).get("type", "unknown")
                out.append(
                    IndexItemResult(rec.record_id, rec.version_seq, IndexOutcome.ERROR, str(reason))
                )
        if conflicts:
            out.extend(self._resolve_conflicts(conflicts, vectors))
        return out

    def _resolve_conflicts(
        self,
        recs: Sequence[StoredRecord],
        vectors: Mapping[uuid.UUID, VectorPayload] | None = None,
    ) -> list[IndexItemResult]:
        """A 409 means the index refused our external version. Classify it strictly.

        With ``version_type=external`` the engine only rejects a write whose version is not
        greater than the stored one, so the stored version must be >= ours. We re-read it and
        require agreement between the engine's own ``_version`` and the document's
        ``version_seq`` before trusting either:

        * stored seq == ours and hash == ours      -> DUPLICATE (exact sequence *and* hash)
        * stored seq == ours, different hash       -> CONFLICT (never silently accepted, I5)
        * stored seq  > ours                       -> STALE (newer, verified sequence)
        * anything else (missing/non-numeric/inconsistent metadata, or a *lower* stored
          sequence after a 409)                    -> ERROR, left pending, safe detail only
        """
        resp = self._call(
            lambda: self._client.mget(
                body={"ids": [str(r.record_id) for r in recs]},
                index=self.index_name,
                params={"_source_includes": "version_seq,content_hash,embedding_fingerprint"},
            )
        )
        found = {d.get("_id"): d for d in resp.get("docs", []) if d.get("found")}
        out: list[IndexItemResult] = []
        for r in recs:
            doc = found.get(str(r.record_id))
            if doc is None:
                out.append(
                    IndexItemResult(r.record_id, r.version_seq, IndexOutcome.ERROR, "vanished")
                )
                continue
            src = doc.get("_source") or {}
            seq, engine_version, stored_hash = (
                src.get("version_seq"),
                doc.get("_version"),
                src.get("content_hash"),
            )
            consistent = (
                isinstance(seq, int)
                and not isinstance(seq, bool)
                and seq >= 1
                and isinstance(engine_version, int)
                and not isinstance(engine_version, bool)
                and engine_version == seq
            )
            if not consistent:
                out.append(
                    IndexItemResult(
                        r.record_id,
                        r.version_seq,
                        IndexOutcome.ERROR,
                        "inconsistent_index_metadata",
                    )
                )
                log.error(
                    "inconsistent index version metadata", extra={"record_id": str(r.record_id)}
                )
                continue
            assert isinstance(seq, int)
            if seq > r.version_seq:
                outcome, detail = IndexOutcome.STALE, f"index holds version_seq {seq}"
            elif seq == r.version_seq:
                payload = (vectors or {}).get(r.record_id) if self.supports_vectors else None
                stored_fp = src.get("embedding_fingerprint")
                if isinstance(stored_hash, str) and stored_hash == r.content_hash:
                    if payload is not None and stored_fp != payload.fingerprint:
                        # Same version and text but the stored vector is missing or different:
                        # an external-version write cannot enrich it. Never call it a duplicate.
                        outcome, detail = IndexOutcome.CONFLICT, "vector_missing_or_different"
                    else:
                        outcome, detail = IndexOutcome.DUPLICATE, None
                else:
                    outcome, detail = IndexOutcome.CONFLICT, "same version_seq, different hash"
                    log.error(
                        "index conflict", extra={"record_id": str(r.record_id), "invariant": "I5"}
                    )
            else:  # seq < ours yet the engine returned 409: cannot be explained; do not guess
                outcome, detail = IndexOutcome.ERROR, "inconsistent_index_metadata"
                log.error("index rejected a newer version", extra={"record_id": str(r.record_id)})
            out.append(IndexItemResult(r.record_id, r.version_seq, outcome, detail))
        return out

    def get_docs(self, ids: Sequence[str], includes: str) -> dict[str, dict[str, Any]]:
        """Fetch ``_source`` subsets (plus the engine ``_version``) for existing documents."""
        if not ids:
            return {}
        resp = self._call(
            lambda: self._client.mget(
                body={"ids": list(ids)},
                index=self.index_name,
                params={"_source_includes": includes},
            )
        )
        return {d["_id"]: d for d in resp.get("docs", []) if d.get("found")}

    def all_ids(self) -> Iterator[str]:
        """Every document ID in this generation (including tombstones and out-of-scope docs)."""
        from opensearchpy import helpers

        for hit in helpers.scan(
            self._client,
            index=self.index_name,
            query={"query": {"match_all": {}}, "_source": False},
            size=500,
            preserve_order=False,
        ):
            yield str(hit["_id"])

    def refresh(self) -> None:
        self._call(lambda: self._client.indices.refresh(index=self.index_name))

    # ------------------------------------------------------------------ search
    def search_public(self, query: PublicSearchQuery) -> SearchPage:
        body = build_public_query(query, self._timeout_ms)
        resp = self._call(lambda: self._client.search(index=self.alias, body=body))
        return self._page(resp, vector=False, scope=query.scope)

    def vector_coverage(self) -> tuple[int, int]:
        """``(eligible documents with a vector, eligible documents)`` in the serving index.

        "Eligible" is exactly the public, active scope every search arm uses, so this number can
        never reveal how many restricted, other-corpus or deleted documents exist.
        """
        if not self.supports_vectors:
            return (0, 0)
        scope = scope_filters(None, None, None)
        total = self._call(
            lambda: self._client.count(
                index=self.alias, body={"query": {"bool": {"filter": scope}}}
            )
        )["count"]
        with_vec = self._call(
            lambda: self._client.count(
                index=self.alias,
                body={"query": {"bool": {"filter": [*scope, {"exists": {"field": "embedding"}}]}}},
            )
        )["count"]
        return (int(with_vec), int(total))

    def _require_vector_ready(self) -> None:
        if not self.supports_vectors:
            raise VectorSearchUnavailable("the serving index generation has no vector field")
        if self.model_key is None:
            raise ModelMismatch("no embedding model is configured for this process")
        now = time.monotonic()
        if now < self._vector_ok_until:
            return
        mappings = self._call(lambda: self._client.indices.get_mapping(index=self.alias))
        if set(mappings) != {self.index_name}:
            raise MappingDriftError("the alias does not resolve to the expected index")
        meta = (mappings[self.index_name].get("mappings", {}).get("_meta") or {}).get(
            "embedding"
        ) or {}
        if meta.get("model_key") != self.model_key or meta.get("dimension") != EMBEDDING_DIM:
            raise ModelMismatch("the index was built for a different embedding model or dimension")
        self._vector_ok_until = now + 30.0

    def search_public_vector(self, query: PublicVectorQuery) -> SearchPage:
        """k-NN search. ``total`` is the candidate count (<= depth), never a global match count."""
        self._require_vector_ready()
        if query.model_key != self.model_key:
            raise ModelMismatch("query vector was produced by a different embedding model")
        if len(query.vector) != EMBEDDING_DIM or not all(math.isfinite(x) for x in query.vector):
            raise BackendError("query vector is invalid")
        body = build_vector_query(query, self._timeout_ms)
        resp = self._call(lambda: self._client.search(index=self.alias, body=body))
        return self._page(resp, vector=True, scope=query.scope)

    def _page(
        self, resp: dict[str, Any], *, vector: bool, scope: SearchScope = PUBLIC_SCOPE
    ) -> SearchPage:
        if resp.get("timed_out"):
            raise BackendTimeout("search timed out inside the engine")
        try:
            raw_hits = resp["hits"]["hits"]
            # The alias may have been swapped (publish/rollback) since this process was configured.
            # Serving another generation under this one's schema labels would misreport vectors,
            # fields and provenance, so refuse rather than guess.
            if any(h.get("_index") not in (None, self.index_name) for h in raw_hits):
                raise MappingDriftError(
                    f"alias {self.alias!r} no longer resolves to {self.index_name!r}"
                )
            hits = [parse_hit(raw, scope) for raw in raw_hits]
            if vector:
                total_value, total_relation = len(hits), "candidates"
            else:
                total = resp["hits"]["total"]
                total_value, total_relation = int(total["value"]), str(total["relation"])
        except ScopeViolation:
            # Fail closed: returning a filtered subset beside the engine's total would reveal
            # that out-of-scope documents matched. Nothing from them is logged.
            log.error("query matched out-of-scope documents", extra={"invariant": "I1"})
            raise
        except (KeyError, TypeError, ValueError):
            raise BackendError("search response is malformed") from None
        return SearchPage(
            hits=hits,
            total=total_value,
            total_relation=total_relation,
            took_ms=int(resp.get("took", 0)),
            index_name=self.index_name,
            index_schema_version=self.schema_version,
        )
