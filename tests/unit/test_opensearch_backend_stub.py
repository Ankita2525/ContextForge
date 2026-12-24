"""OpenSearchBackend logic against a STUB client (unit-test fake).

These tests prove request shaping, 409 resolution and error mapping only. They say nothing
about real OpenSearch behavior or BM25 ranking: see tests/integration/test_opensearch.py.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from opensearchpy import exceptions as osx

from contextforge.search.backend import (
    BackendError,
    BackendTimeout,
    BackendUnavailable,
    IndexOutcome,
    MappingDriftError,
    PublicSearchQuery,
    ScopeViolation,
)
from contextforge.search.mapping import index_body
from contextforge.search.opensearch_backend import OpenSearchBackend
from tests.unit.test_mapping_and_query import raw_hit, stored


class StubClient:
    def __init__(self) -> None:
        self.exists = False
        self.mappings: dict[str, Any] | None = None
        self.created: list[dict[str, Any]] = []
        self.bulk_bodies: list[list[dict[str, Any]]] = []
        self.bulk_statuses: list[int] | None = None
        self.mget_docs: list[dict[str, Any]] = []
        self.search_response: dict[str, Any] = {
            "took": 2,
            "timed_out": False,
            "hits": {"total": {"value": 0, "relation": "eq"}, "hits": []},
        }
        self.raise_on: dict[str, Exception] = {}
        self.planted_settings: dict[str, Any] | None = None
        self.indices = SimpleNamespace(
            exists=self._exists,
            create=self._create,
            get_mapping=self._get_mapping,
            get_settings=self._get_settings,
            refresh=lambda **k: {},
        )
        self.cluster = SimpleNamespace(
            health=lambda **k: self._maybe("health", {"status": "green"})
        )

    def _maybe(self, name: str, value: Any) -> Any:
        if name in self.raise_on:
            raise self.raise_on[name]
        return value

    def _exists(self, **kw: Any) -> bool:
        return self._maybe("exists", self.exists)

    def _create(self, *, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self._maybe("create", None)
        self.created.append({"index": index, "body": body})
        self.exists = True
        self.mappings = {index: {"mappings": copy.deepcopy(body["mappings"])}}
        return {"acknowledged": True}

    def _get_mapping(self, *, index: str) -> dict[str, Any]:
        self._maybe("get_mapping", None)
        if self.mappings is None:
            raise osx.NotFoundError(404, "index_not_found_exception", {})
        return self.mappings

    def _get_settings(self, *, index: str) -> dict[str, Any]:
        for c in self.created:
            if c["index"] == index:
                return {index: {"settings": copy.deepcopy(c["body"]["settings"])}}
        # A hand-planted index: healthy settings unless the test overrides them.
        return {index: {"settings": self.planted_settings or index_body()["settings"]}}

    def bulk(self, *, body: list[dict[str, Any]]) -> dict[str, Any]:
        self._maybe("bulk", None)
        self.bulk_bodies.append(body)
        n = len(body) // 2
        statuses = self.bulk_statuses or [201] * n
        return {"items": [{"index": {"status": s, "error": {"type": "boom"}}} for s in statuses]}

    def mget(self, *, body: dict[str, Any], index: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"docs": self.mget_docs}

    def search(self, *, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self._maybe("search", None)
        self.last_search = {"index": index, "body": body}
        return self.search_response


def backend(client: StubClient) -> OpenSearchBackend:
    return OpenSearchBackend(
        client,  # type: ignore[arg-type]
        "cf-unit",
        clock=lambda: datetime(2026, 5, 5, tzinfo=UTC),
    )


def test_ensure_index_creates_versioned_index_with_alias_and_strict_mapping() -> None:
    c = StubClient()
    backend(c).ensure_index()
    assert c.created[0]["index"] == "cf-unit-v3"
    assert c.created[0]["body"]["aliases"] == {"cf-unit": {}}
    assert c.created[0]["body"]["mappings"]["dynamic"] == "strict"


def test_ensure_index_is_idempotent_when_mapping_matches() -> None:
    c = StubClient()
    c.exists = True
    c.mappings = {"cf-unit-v3": {"mappings": index_body()["mappings"]}}
    backend(c).ensure_index()
    assert c.created == []


def test_ensure_index_refuses_an_index_without_knn_or_the_analyzers() -> None:
    c = StubClient()
    c.exists = True
    c.mappings = {"cf-unit-v3": {"mappings": index_body()["mappings"]}}
    c.planted_settings = {"index": {"knn": "false"}}  # k-NN off and no custom analysers
    with pytest.raises(MappingDriftError, match=r"knn.*cf_ident|cf_ident.*knn"):
        backend(c).ensure_index()


def test_ensure_index_refuses_an_index_built_for_another_embedding_model() -> None:
    c = StubClient()
    c.exists = True
    body = index_body(3, model_key="some-other-model@abc+r1")
    c.mappings = {"cf-unit-v3": {"mappings": body["mappings"]}}
    b = OpenSearchBackend(
        c,  # type: ignore[arg-type]
        "cf-unit",
        model_key="bge-small-en-v1.5@5c38ec7c405e+r1",
    )
    with pytest.raises(MappingDriftError, match="embedding model_key differs"):
        b.ensure_index()


def test_v2_generation_creates_a_v2_index_without_vectors() -> None:
    c = StubClient()
    b = OpenSearchBackend(c, "cf-unit", schema_version=2)  # type: ignore[arg-type]
    b.ensure_index()
    assert c.created[0]["index"] == "cf-unit-v2" and not b.supports_vectors
    assert "embedding" not in c.created[0]["body"]["mappings"]["properties"]


def test_ensure_index_refuses_drifted_mapping() -> None:
    c = StubClient()
    c.exists = True
    drifted = index_body()["mappings"]
    drifted["dynamic"] = "true"
    c.mappings = {"cf-unit-v3": {"mappings": drifted}}
    with pytest.raises(MappingDriftError, match="dynamic"):
        backend(c).ensure_index()


def test_check_index_requires_alias_to_resolve_to_exactly_the_expected_index() -> None:
    c = StubClient()
    c.mappings = {"cf-unit-v3": {"mappings": index_body()["mappings"]}, "other": {"mappings": {}}}
    with pytest.raises(MappingDriftError, match="resolves to"):
        backend(c).check_index()


def test_a_pre_existing_v1_index_is_reported_as_drift_not_silently_reused() -> None:
    c = StubClient()
    c.mappings = {"cf-unit-v1": {"mappings": index_body()["mappings"]}}
    with pytest.raises(MappingDriftError, match="resolves to"):
        backend(c).check_index()


def test_missing_alias_is_a_clear_error_not_a_crash() -> None:
    with pytest.raises(BackendError, match="index create"):
        backend(StubClient()).check_index()


def test_concurrent_create_race_is_tolerated() -> None:
    c = StubClient()
    c.raise_on["create"] = osx.RequestError(
        400,
        "resource_already_exists_exception",
        {"error": {"type": "resource_already_exists_exception"}},
    )
    c.mappings = {"cf-unit-v3": {"mappings": index_body()["mappings"]}}
    backend(c).ensure_index()  # must not raise


def test_bulk_uses_external_versioning_with_version_seq_and_deterministic_id() -> None:
    c = StubClient()
    rec = stored()
    res = backend(c).index_records([rec])
    meta, doc = c.bulk_bodies[0]
    assert meta["index"] == {
        "_index": "cf-unit-v3",
        "_id": str(rec.record_id),
        "version": 3,
        "version_type": "external",
    }
    assert doc["indexed_at"] == "2026-05-05T00:00:00+00:00"
    assert res[0].outcome is IndexOutcome.INDEXED


def mget_doc(rec: Any, **over: Any) -> dict[str, Any]:
    """An mget document as a real engine returns it: `_version` is the external version."""
    seq = over.pop("version_seq", rec.version_seq)
    src: dict[str, Any] = {"version_seq": seq, "content_hash": rec.content_hash}
    src.update(over.pop("source", {}))
    doc: dict[str, Any] = {
        "_id": str(rec.record_id),
        "found": True,
        "_version": seq,
        "_source": src,
    }
    doc.update(over)
    return doc


def resolve(rec: Any, doc: dict[str, Any] | None):
    c = StubClient()
    c.bulk_statuses = [409]
    c.mget_docs = [] if doc is None else [doc]
    return backend(c).index_records([rec])[0]


def test_409_with_same_version_and_hash_is_duplicate() -> None:
    rec = stored()
    assert resolve(rec, mget_doc(rec)).outcome is IndexOutcome.DUPLICATE


def test_409_with_same_version_but_different_hash_is_a_conflict() -> None:
    rec = stored()
    out = resolve(rec, mget_doc(rec, source={"content_hash": "x" * 64}))
    assert out.outcome is IndexOutcome.CONFLICT


def test_409_with_newer_indexed_version_is_stale() -> None:
    rec = stored()  # version_seq 3
    out = resolve(rec, mget_doc(rec, version_seq=9, source={"content_hash": "y"}))
    assert out.outcome is IndexOutcome.STALE and "9" in (out.detail or "")


def test_409_with_newer_sequence_is_stale_even_when_the_hash_happens_to_match() -> None:
    rec = stored()  # version_seq 3
    out = resolve(rec, mget_doc(rec, version_seq=4))  # same content_hash, newer verified seq
    assert out.outcome is IndexOutcome.STALE and "4" in (out.detail or "")


@pytest.mark.parametrize(
    "doc_over",
    [
        # Equal hash but a LOWER stored sequence must not be accepted as a duplicate (review #3):
        {"version_seq": 2},
        {"version_seq": 1},
        # missing / malformed sequence
        {"source": {"version_seq": None}, "_version": 3},
        {"source": {"version_seq": "3"}, "_version": 3},
        {"source": {"version_seq": True}, "_version": 1},
        {"source": {"version_seq": 0}, "_version": 0},
        # source sequence disagrees with the engine's own external version
        {"_version": 7},
        {"_version": None},
    ],
)
def test_409_with_missing_or_inconsistent_metadata_is_a_safe_error_never_duplicate(
    doc_over: dict[str, Any],
) -> None:
    rec = stored()  # version_seq 3
    doc = (
        mget_doc(rec, version_seq=doc_over["version_seq"])
        if "version_seq" in doc_over
        else mget_doc(rec)
    )
    doc.update({k: v for k, v in doc_over.items() if k not in ("source", "version_seq")})
    doc["_source"] = {**doc["_source"], **doc_over.get("source", {})}
    out = resolve(rec, doc)
    assert out.outcome is IndexOutcome.ERROR
    assert out.detail == "inconsistent_index_metadata"
    assert out.outcome not in (IndexOutcome.DUPLICATE, IndexOutcome.STALE)


def test_409_for_a_missing_document_is_an_error() -> None:
    assert resolve(stored(), None).outcome is IndexOutcome.ERROR


def test_missing_hash_with_equal_sequence_is_a_conflict_not_a_duplicate() -> None:
    rec = stored()
    doc = mget_doc(rec)
    del doc["_source"]["content_hash"]
    assert resolve(rec, doc).outcome is IndexOutcome.CONFLICT


def test_inconsistent_metadata_logs_no_document_content(caplog: pytest.LogCaptureFixture) -> None:
    rec = stored()
    with caplog.at_level("ERROR"):
        resolve(rec, mget_doc(rec, _version=99))
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "inconsistent index version metadata" in text
    assert rec.draft.title not in text and rec.content_hash not in text


def test_other_bulk_failures_are_errors_and_never_acknowledged() -> None:
    c = StubClient()
    c.bulk_statuses = [400]
    assert backend(c).index_records([stored()])[0].outcome is IndexOutcome.ERROR


def test_bulk_response_length_mismatch_is_rejected() -> None:
    c = StubClient()
    c.bulk_statuses = [201, 201]
    with pytest.raises(BackendError):
        backend(c).index_records([stored()])


def test_search_goes_through_alias_with_public_filters() -> None:
    c = StubClient()
    page = backend(c).search_public(PublicSearchQuery(text="x", limit=3))
    assert c.last_search["index"] == "cf-unit"
    assert {"term": {"corpus_id": "public"}} in c.last_search["body"]["query"]["bool"]["filter"]
    assert page.hits == [] and page.index_name == "cf-unit-v3"


def test_engine_side_timeout_is_surfaced_not_partial_results() -> None:
    c = StubClient()
    c.search_response["timed_out"] = True
    with pytest.raises(BackendTimeout):
        backend(c).search_public(PublicSearchQuery(text="x", limit=3))


def test_transport_errors_are_mapped_without_leaking_details() -> None:
    c = StubClient()
    c.raise_on["search"] = osx.ConnectionError("N/A", "secret-host:9200 refused", Exception("x"))
    with pytest.raises(BackendUnavailable) as exc:
        backend(c).search_public(PublicSearchQuery(text="x", limit=3))
    assert "secret-host" not in str(exc.value)
    c.raise_on["search"] = osx.ConnectionTimeout("TIMEOUT", "slow", Exception("x"))
    with pytest.raises(BackendTimeout):
        backend(c).search_public(PublicSearchQuery(text="x", limit=3))
    c.raise_on["search"] = osx.TransportError(500, "internal", {})
    with pytest.raises(BackendError, match="HTTP 500"):
        backend(c).search_public(PublicSearchQuery(text="x", limit=3))


def test_health_reports_unhealthy_instead_of_raising() -> None:
    c = StubClient()
    c.raise_on["health"] = osx.ConnectionError("N/A", "down", Exception("x"))
    h = backend(c).health()
    assert not h.ok and "unreachable" in h.detail
    c2 = StubClient()
    c2.cluster = SimpleNamespace(health=lambda **k: {"status": "red"})
    assert not backend(c2).health().ok


def test_search_against_a_missing_alias_is_a_backend_error_not_a_raw_404() -> None:
    c = StubClient()
    c.raise_on["search"] = osx.NotFoundError(404, "index_not_found_exception", {})
    with pytest.raises(BackendError, match="index create"):
        backend(c).search_public(PublicSearchQuery(text="x", limit=3))


def scoped_response(src_over: dict[str, Any], *, total: int = 41) -> dict[str, Any]:
    good = {
        "record_id": "good-1",
        "source_id": "github_issue:fastapi/fastapi#1",
        "source_type": "github_issue",
        "title": "ok",
        "content": "body",
        "source_url": "https://github.com/fastapi/fastapi/issues/1",
        "source_version": "v",
        "version_seq": 1,
        "repository_license_spdx": "MIT",
        "repository_license_url": "https://example.test/LICENSE",
        "attribution": "a",
        "acl_principals": [],
        "corpus_id": "public",
        "visibility": "public",
        "tombstoned": False,
    }
    bad = {**good, "record_id": "LEAKY-ID-2", "title": "LEAKY-TITLE", **src_over}
    return {
        "took": 1,
        "timed_out": False,
        "hits": {
            "total": {"value": total, "relation": "eq"},
            "hits": [{"_score": 2.0, "_source": good}, {"_score": 1.0, "_source": bad}],
        },
    }


@pytest.mark.parametrize(
    "violation",
    [{"corpus_id": "tenant-a"}, {"visibility": "restricted"}, {"tombstoned": True}],
)
def test_out_of_scope_hit_fails_the_whole_search_with_no_partial_page_or_total(
    violation: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    c = StubClient()
    c.search_response = scoped_response(violation)
    with caplog.at_level("DEBUG"), pytest.raises(ScopeViolation) as exc:
        backend(c).search_public(PublicSearchQuery(text="x", limit=3))
    logged = " ".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    for secret in ("LEAKY-ID-2", "LEAKY-TITLE", "tenant-a"):
        assert secret not in str(exc.value) and secret not in logged
    assert "I1" in logged  # the invariant violation is still recorded


def test_in_scope_response_returns_engine_total() -> None:
    c = StubClient()
    resp = scoped_response({}, total=41)
    c.search_response = resp
    page = backend(c).search_public(PublicSearchQuery(text="x", limit=3))
    assert page.total == 41 and len(page.hits) == 2


def test_malformed_search_response_is_a_backend_error() -> None:
    c = StubClient()
    c.search_response = {"took": 1, "timed_out": False, "hits": {"hits": []}}
    with pytest.raises(BackendError, match="malformed"):
        backend(c).search_public(PublicSearchQuery(text="x", limit=3))


def test_search_refuses_hits_from_a_different_index_generation() -> None:
    """After an alias swap/rollback a stale-configured process must fail closed, not mislabel."""
    c = StubClient()
    raw = {"_score": 1.0, "_index": "cf-unit-v2", "_source": raw_hit()["_source"]}
    c.search_response = {
        "took": 1,
        "timed_out": False,
        "hits": {"total": {"value": 1, "relation": "eq"}, "hits": [raw]},
    }
    with pytest.raises(MappingDriftError, match="no longer resolves"):
        backend(c).search_public(PublicSearchQuery(text="x", limit=5))
    raw["_index"] = "cf-unit-v3"
    assert len(backend(c).search_public(PublicSearchQuery(text="x", limit=5)).hits) == 1


# ----------------------------------------------------------------------- Phase 2: vectors
from contextforge.search.backend import (  # noqa: E402
    ModelMismatch,
    PublicVectorQuery,
    VectorPayload,
    VectorSearchUnavailable,
)

MODEL = "unit-model@x+r1"


def vbackend(c: StubClient, **kw: Any) -> OpenSearchBackend:
    return OpenSearchBackend(
        c,  # type: ignore[arg-type]
        "cf-unit",
        clock=lambda: datetime(2026, 5, 5, tzinfo=UTC),
        model_key=kw.pop("model_key", MODEL),
        **kw,
    )


def vquery(**over: Any) -> PublicVectorQuery:
    base: dict[str, Any] = {"vector": tuple([0.05] * 384), "model_key": MODEL, "depth": 5}
    base.update(over)
    return PublicVectorQuery(**base)


def ready_stub() -> StubClient:
    c = StubClient()
    c.exists = True
    c.mappings = {"cf-unit-v3": {"mappings": index_body(3, model_key=MODEL)["mappings"]}}
    return c


def one_hit_response(**src: Any) -> dict[str, Any]:
    h = {"_score": 0.9, "_index": "cf-unit-v3", "_source": raw_hit(**src)["_source"]}
    return {
        "took": 3,
        "timed_out": False,
        "hits": {"total": {"value": 1, "relation": "eq"}, "hits": [h]},
    }


def test_vector_search_returns_candidates_not_the_engine_total() -> None:
    c = ready_stub()
    c.search_response = one_hit_response()
    c.search_response["hits"]["total"] = {"value": 99999, "relation": "eq"}  # must be ignored
    page = vbackend(c).search_public_vector(vquery())
    assert page.total == 1 and page.total_relation == "candidates"
    assert page.index_schema_version == 3 and len(page.hits) == 1


def test_vector_search_refuses_an_index_built_for_another_model() -> None:
    c = ready_stub()
    other = vbackend(c, model_key="a-different-model@y+r1")
    with pytest.raises(ModelMismatch):
        other.search_public_vector(vquery(model_key="a-different-model@y+r1"))
    with pytest.raises(ModelMismatch):  # query vector from a model that is not this process's
        vbackend(c).search_public_vector(vquery(model_key="someone-else@z+r1"))
    with pytest.raises(ModelMismatch):  # no model configured at all
        OpenSearchBackend(c, "cf-unit").search_public_vector(vquery())  # type: ignore[arg-type]


def test_vector_search_refuses_v2_generation_and_bad_vectors() -> None:
    c = StubClient()
    v2 = OpenSearchBackend(c, "cf-unit", schema_version=2, model_key=MODEL)  # type: ignore[arg-type]
    with pytest.raises(VectorSearchUnavailable):
        v2.search_public_vector(vquery())
    ready = ready_stub()
    for bad in (tuple([0.1] * 10), tuple([float("nan")] * 384)):
        with pytest.raises(BackendError):
            vbackend(ready).search_public_vector(vquery(vector=bad))
    assert ready.created == []  # nothing was sent for invalid input


def test_vector_search_fails_closed_on_out_of_scope_hits() -> None:
    for violation in ({"corpus_id": "tenant-a"}, {"visibility": "restricted"}, {"tombstoned": True},
                      {"acl_principals": ["user:alice"]}):  # fmt: skip
        c = ready_stub()
        c.search_response = one_hit_response(**violation)
        with pytest.raises(ScopeViolation):
            vbackend(c).search_public_vector(vquery())


def test_vector_check_caches_the_alias_probe_briefly() -> None:
    c = ready_stub()
    calls = {"n": 0}
    real = c.indices.get_mapping

    def counting(**kw: Any) -> Any:
        calls["n"] += 1
        return real(**kw)

    c.indices.get_mapping = counting
    c.search_response = one_hit_response()
    b = vbackend(c)
    for _ in range(5):
        b.search_public_vector(vquery())
    assert calls["n"] == 1  # one mapping probe, not one per query


def test_bulk_projects_vectors_and_refuses_a_foreign_model() -> None:
    c = ready_stub()
    rec = stored()
    payload = VectorPayload(MODEL, "f" * 64, tuple([0.05] * 384))
    res = vbackend(c).index_records([rec], {rec.record_id: payload})
    _meta, doc = c.bulk_bodies[0]
    assert res[0].outcome is IndexOutcome.INDEXED
    assert doc["embedding_model"] == MODEL and len(doc["embedding"]) == 384
    assert doc["embedding_fingerprint"] == "f" * 64
    wrong = VectorPayload("other@x+r1", "f" * 64, tuple([0.05] * 384))
    with pytest.raises(ModelMismatch):
        vbackend(c).index_records([rec], {rec.record_id: wrong})
    short = VectorPayload(MODEL, "f" * 64, tuple([0.05] * 10))
    with pytest.raises(ModelMismatch):
        vbackend(c).index_records([rec], {rec.record_id: short})


def test_a_v2_backend_projects_without_any_v3_field() -> None:
    c = StubClient()
    rec = stored()
    payload = VectorPayload(MODEL, "f" * 64, tuple([0.05] * 384))
    OpenSearchBackend(c, "cf-unit", schema_version=2).index_records(  # type: ignore[arg-type]
        [rec], {rec.record_id: payload}
    )
    _, doc = c.bulk_bodies[0]
    assert "embedding" not in doc and "parent_id" not in doc and "rights_status" not in doc


def test_create_generation_never_attaches_the_alias_and_reuses_only_a_clean_index() -> None:
    c = StubClient()
    b = vbackend(c)
    assert b.create_generation() is True
    assert "aliases" not in c.created[0]["body"]  # the alias is only moved by an explicit publish
    assert c.created[0]["body"]["mappings"]["_meta"]["embedding"]["model_key"] == MODEL
    assert b.create_generation() is False  # already exists, drift-checked and reused
    c.mappings[b.index_name]["mappings"]["dynamic"] = "true"  # type: ignore[index]
    with pytest.raises(MappingDriftError):
        b.create_generation()
