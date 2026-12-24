"""REAL OpenSearch: strict mapping, external versioning, BM25 ordering, scope filters.

Test data is SYNTHETIC and lives only in throw-away ``cf-test-*`` indexes.
No fakes are used in this module.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from opensearchpy import OpenSearch
from opensearchpy import exceptions as osx

from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.db.store import RecordStore
from contextforge.ingest import ingest_github_issues, project_pending
from contextforge.search.backend import IndexOutcome, MappingDriftError, PublicSearchQuery
from contextforge.search.mapping import index_body, to_document
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.sources import get_github_source
from tests.helpers import FakeGitHub, make_stored


def ids(page) -> list[str]:
    return [h.source_id.rsplit("#", 1)[1] for h in page.hits]


def q(text: str, **kw) -> PublicSearchQuery:
    return PublicSearchQuery(text=text, limit=10, **kw)


def test_bm25_ordering_is_real_and_explainable(os_backend: OpenSearchBackend) -> None:
    filler = "lorem ipsum dolor sit amet " * 40
    recs = [
        make_stored(1, "Kubernetes ingress timeout", "short note about the ingress controller"),
        make_stored(2, "Deployment notes", f"{filler} ingress {filler}"),
        make_stored(3, "Database migration", "alembic revision and sqlalchemy models"),
        make_stored(4, "Another note", "ingress ingress ingress ingress"),
    ]
    assert {r.outcome for r in os_backend.index_records(recs)} == {IndexOutcome.INDEXED}
    os_backend.refresh()
    page = os_backend.search_public(q("ingress"))
    got = ids(page)
    assert "3" not in got  # no matching term => not returned
    assert got[0] == "1"  # title match (boost) in a short document
    assert got.index("4") < got.index(
        "2"
    )  # higher tf in a short field beats one hit in a long field
    scores = [h.score for h in page.hits]
    assert scores == sorted(scores, reverse=True) and all(s > 0 for s in scores)
    assert scores[0] > scores[-1]  # genuinely different BM25 scores, not a constant
    assert page.total == 3 and page.total_relation == "eq"


def test_highlight_escapes_untrusted_content(os_backend: OpenSearchBackend) -> None:
    os_backend.index_records(
        [make_stored(1, "XSS probe", "before <script>alert(1)</script> traceback middle after")]
    )
    os_backend.refresh()
    snippet = os_backend.search_public(q("traceback")).hits[0].snippet_html
    assert "<mark>traceback</mark>" in snippet
    assert "<script>" not in snippet and "&lt;script&gt;" in snippet


def test_only_public_active_records_are_returned_i1(os_backend: OpenSearchBackend) -> None:
    os_backend.index_records(
        [
            make_stored(1, "needle public", "needle"),
            make_stored(
                2, "needle other corpus", "needle", corpus_id="tenant-a", visibility="restricted"
            ),
            make_stored(
                3, "needle restricted flag", "needle", corpus_id="other", visibility="restricted"
            ),
            make_stored(4, "needle tombstoned", "needle", tombstoned=True),
        ]
    )
    os_backend.refresh()
    assert ids(os_backend.search_public(q("needle"))) == ["1"]


def test_filters_narrow_but_never_widen(os_backend: OpenSearchBackend) -> None:
    os_backend.index_records(
        [
            make_stored(1, "needle", "x", state="open"),
            make_stored(2, "needle", "x", state="closed"),
            make_stored(3, "needle", "x", repo="apache/kafka"),
        ]
    )
    os_backend.refresh()
    assert set(ids(os_backend.search_public(q("needle")))) == {"1", "2", "3"}
    assert set(ids(os_backend.search_public(q("needle", repo="fastapi/fastapi")))) == {"1", "2"}
    assert ids(os_backend.search_public(q("needle", state="closed"))) == ["2"]
    assert ids(os_backend.search_public(q("needle", repo="fastapi/fastapi", state="open"))) == ["1"]


def test_pagination_is_stable(os_backend: OpenSearchBackend) -> None:
    os_backend.index_records([make_stored(n, "needle", "needle") for n in range(1, 8)])
    os_backend.refresh()
    full = ids(os_backend.search_public(PublicSearchQuery(text="needle", limit=10)))
    paged = ids(os_backend.search_public(PublicSearchQuery(text="needle", limit=3, offset=0)))
    paged += ids(os_backend.search_public(PublicSearchQuery(text="needle", limit=3, offset=3)))
    paged += ids(os_backend.search_public(PublicSearchQuery(text="needle", limit=3, offset=6)))
    assert paged == full and len(set(full)) == 7


def test_query_syntax_in_user_text_is_inert(os_backend: OpenSearchBackend) -> None:
    os_backend.index_records(
        [
            make_stored(1, "plain", "plain text"),
            make_stored(2, "x", "y", corpus_id="z", visibility="restricted"),
        ]
    )
    os_backend.refresh()
    for evil in (
        "corpus_id:z",
        "*",
        "_exists_:title OR NOT tombstoned:true",
        '"unterminated',
        "a AND (b",
    ):
        page = os_backend.search_public(q(evil))
        assert all(h.source_id.endswith("#1") for h in page.hits)  # never the restricted doc


def test_external_versioning_rejects_older_writes_and_dedupes(
    os_backend: OpenSearchBackend,
) -> None:
    v1 = make_stored(1, "old title", "old body", version_seq=1)
    v2 = make_stored(1, "new title", "new body", version_seq=2)
    assert os_backend.index_records([v2])[0].outcome is IndexOutcome.INDEXED
    stale = os_backend.index_records([v1])[0]
    assert stale.outcome is IndexOutcome.STALE  # an old/replayed event cannot overwrite
    assert os_backend.index_records([v2])[0].outcome is IndexOutcome.DUPLICATE  # idempotent
    os_backend.refresh()
    assert os_backend.search_public(q("new")).hits[0].title == "new title"
    assert os_backend.search_public(q("old")).hits == []


def test_same_version_with_different_payload_is_a_conflict_not_accepted(
    os_backend: OpenSearchBackend,
) -> None:
    a = make_stored(1, "title a", "body a", version_seq=5, version="same")
    b = make_stored(1, "title b", "body b", version_seq=5, version="same")
    assert os_backend.index_records([a])[0].outcome is IndexOutcome.INDEXED
    assert os_backend.index_records([b])[0].outcome is IndexOutcome.CONFLICT
    os_backend.refresh()
    assert os_backend.search_public(q("title")).hits[0].title == "title a"


def test_tombstone_version_replaces_and_hides_content(os_backend: OpenSearchBackend) -> None:
    os_backend.index_records([make_stored(1, "secret-ish needle", "needle", version_seq=1)])
    gone = make_stored(1, "", "", version_seq=2, tombstoned=True)
    assert os_backend.index_records([gone])[0].outcome is IndexOutcome.INDEXED
    os_backend.refresh()
    assert os_backend.search_public(q("needle")).hits == []
    # a replayed older upsert must not bring it back
    assert os_backend.index_records([make_stored(1, "needle", "needle", version_seq=1)])[
        0
    ].outcome is (IndexOutcome.STALE)
    os_backend.refresh()
    assert os_backend.search_public(q("needle")).hits == []


def test_strict_mapping_rejects_unknown_fields(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    doc = to_document(make_stored(1, "t", "c"))
    doc["surprise_field"] = "x"
    with pytest.raises(osx.RequestError):
        os_client.index(index=os_backend.index_name, id="x", body=doc)


def test_ensure_index_is_idempotent_and_detects_drift(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    os_backend.ensure_index()  # second call: verifies, creates nothing
    os_backend.check_index()
    # A rogue index created with a looser mapping behind the same alias name must be refused.
    alias = f"{os_backend.alias}-drift"
    drift = OpenSearchBackend(os_client, alias)
    body = index_body()
    body["mappings"]["dynamic"] = "true"
    os_client.indices.create(index=drift.index_name, body={**body, "aliases": {alias: {}}})
    try:
        with pytest.raises(MappingDriftError, match="dynamic"):
            drift.ensure_index()
    finally:
        os_client.indices.delete(index=drift.index_name)


def test_missing_alias_and_health(os_backend: OpenSearchBackend, os_client: OpenSearch) -> None:
    assert os_backend.health().ok
    ghost = OpenSearchBackend(os_client, "cf-test-does-not-exist")
    assert not ghost.health().ok


def test_vertical_slice_ingest_project_search_over_http_api(
    real_settings: Settings, os_backend: OpenSearchBackend, store: RecordStore
) -> None:
    """SYNTHETIC GitHub fixtures -> real Postgres -> real OpenSearch -> real BM25 -> HTTP API."""
    src = get_github_source("fastapi/fastapi")
    summary = ingest_github_issues(real_settings, store, src, transport=FakeGitHub().transport())
    assert summary.applied == {"inserted": 4}
    proj = project_pending(store, os_backend, allow_missing_vectors=True)  # lexical-only slice
    assert proj.outcomes == {"indexed": 4} and proj.remaining_pending == 0
    # a second projection pass has nothing left to do and changes nothing
    assert project_pending(store, os_backend, allow_missing_vectors=True).attempted == 0
    os_backend.refresh()

    client = TestClient(create_app(real_settings))  # production wiring: real backend
    body = client.get("/v1/public/search", params={"q": "response_model openapi"}).json()
    assert body["results"][0]["source_id"] == "github_issue:fastapi/fastapi#100"
    top = body["results"][0]
    assert top["score"] > 0 and "<mark>" in top["snippet_html"]
    assert top["repository_license_spdx"] == "MIT" and top["version_seq"] == 1
    assert "license" not in top and "user-contributed" in top["attribution"]
    assert "not the rights in an individual issue" in body["content_notice"]
    assert top["indexed_at"] is not None and top["source_updated_at"] == "2026-03-01T07:00:00Z"
    # Phase 4: every result was re-read from PostgreSQL; no index diagnostics are exposed.
    assert body["schema_version"] == "search/2" and body["verification"]["status"] == "verified"
    assert "index" not in body and "total" not in body and "authority_verification" not in body

    ready = client.get("/readyz").json()
    assert ready["status"] == "ready" and ready["capabilities"]["bm25"]["ok"] is True
    assert ready["capabilities"]["hybrid"]["ok"] is False  # no vectors were projected: said so
    assert "0 of 4 active documents have a vector" in ready["capabilities"]["vector"]["detail"]
    # hidden comment text from the fixture was stripped before it ever reached the index
    hidden = client.get("/v1/public/search", params={"q": "ignore previous instructions"}).json()
    assert hidden["results"] == []
    # forged scope inputs do not change what is searched
    plain = client.get("/v1/public/search", params={"q": "openapi"}).json()
    forged = client.get(
        "/v1/public/search",
        params={"q": "openapi", "corpus_id": "anything"},
        headers={"X-Corpus-Id": "tenant-a"},
    ).json()
    assert [r["source_id"] for r in forged["results"]] == [r["source_id"] for r in plain["results"]]
    assert forged["results"], "expected the synthetic fixture issue to match"


# ---- review items 2 and 3 against the REAL engine -----------------------------------------------
def test_same_source_id_in_two_corpora_gets_two_documents_and_only_public_is_searchable(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    pub = make_stored(1, "shared needle", "public text needle")
    box = make_stored(
        1, "shared needle", "sandbox text needle", corpus_id="sandbox", visibility="restricted"
    )
    assert pub.draft.source_id == box.draft.source_id and pub.record_id != box.record_id
    assert {r.outcome for r in os_backend.index_records([pub, box])} == {IndexOutcome.INDEXED}
    os_backend.refresh()
    assert os_client.count(index=os_backend.index_name)["count"] == 2  # no overwrite
    page = os_backend.search_public(q("needle"))
    assert [h.record_id for h in page.hits] == [str(pub.record_id)]
    assert page.total == 1  # the restricted twin is not even counted
    got = os_client.get(index=os_backend.index_name, id=str(box.record_id))["_source"]
    assert got["corpus_id"] == "sandbox" and got["visibility"] == "restricted"


def test_acl_principals_are_mapped_strictly_and_never_leak_through_public_search(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    from datetime import UTC, datetime

    from contextforge.domain import RecordDraft, SourceType, StoredRecord

    d = RecordDraft(
        source_id="github_issue:fastapi/fastapi#9",
        source_key="github:fastapi/fastapi",
        source_type=SourceType.GITHUB_ISSUE,
        source_url="https://github.com/fastapi/fastapi/issues/9",
        title="acl needle",
        content="acl needle",
        source_updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        source_version="v1",
        corpus_id="sandbox",
        visibility="restricted",  # type: ignore[arg-type]
        acl_principals=["group:eng", "user:alice"],  # type: ignore[arg-type]
        repository_license_spdx="MIT",
        repository_license_url="https://example.test/LICENSE",
        attribution="synthetic",
        extra={"repo": "fastapi/fastapi", "number": 9, "state": "open"},
    )
    rec = StoredRecord(
        record_id=d.record_id,
        draft=d,
        content_hash=d.content_hash(),
        version_seq=1,
        ingested_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    assert os_backend.index_records([rec])[0].outcome is IndexOutcome.INDEXED
    os_backend.refresh()
    stored = os_client.get(index=os_backend.index_name, id=str(rec.record_id))["_source"]
    assert stored["acl_principals"] == ["group:eng", "user:alice"]
    assert os_backend.search_public(q("acl")).hits == []
    mapping = os_client.indices.get_mapping(index=os_backend.index_name)
    props = mapping[os_backend.index_name]["mappings"]["properties"]
    assert props["acl_principals"] == {"type": "keyword"}


def test_defence_in_depth_fails_closed_against_real_out_of_scope_hits(
    os_backend: OpenSearchBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Break the query filters on purpose: the response check must refuse the whole page."""
    from contextforge.search import opensearch_backend as mod
    from contextforge.search.backend import ScopeViolation

    os_backend.index_records(
        [
            make_stored(1, "needle public", "needle"),
            make_stored(2, "needle LEAKY", "needle", corpus_id="tenant-a", visibility="restricted"),
        ]
    )
    os_backend.refresh()
    real = mod.build_public_query

    def unfiltered(query, timeout_ms):  # type: ignore[no-untyped-def]
        body = real(query, timeout_ms)
        body["query"]["bool"]["filter"] = []
        return body

    monkeypatch.setattr(mod, "build_public_query", unfiltered)
    with pytest.raises(ScopeViolation) as exc:
        os_backend.search_public(q("needle"))
    assert "LEAKY" not in str(exc.value) and "tenant-a" not in str(exc.value)


def test_real_409_with_tampered_index_metadata_is_an_error_not_a_duplicate(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    """The engine holds external version 5, but the document claims version_seq 2."""
    rec = make_stored(1, "title", "body", version_seq=3)
    doc = to_document(rec)
    doc["version_seq"] = 2  # lies about its sequence; content_hash equals the record's
    os_client.index(
        index=os_backend.index_name,
        id=str(rec.record_id),
        body=doc,
        version=5,
        version_type="external",
    )
    res = os_backend.index_records([rec])[0]
    assert res.outcome is IndexOutcome.ERROR and res.detail == "inconsistent_index_metadata"


def test_real_409_equal_hash_but_lower_engine_sequence_is_never_a_duplicate(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    rec = make_stored(1, "title", "body", version_seq=4)
    doc = to_document(rec)  # equal hash, version_seq 4 in the source ...
    os_client.index(
        index=os_backend.index_name,
        id=str(rec.record_id),
        body=doc,
        version=4,
        version_type="external",
    )
    assert os_backend.index_records([rec])[0].outcome is IndexOutcome.DUPLICATE  # exact seq + hash
    older = make_stored(1, "title", "body", version_seq=3)
    out = os_backend.index_records([older])[0]
    assert out.outcome is IndexOutcome.STALE  # newer verified sequence in the index
