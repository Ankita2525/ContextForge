"""REAL PostgreSQL + REAL OpenSearch: v2 -> v3 rebuild, validation gate, alias swap, rollback.

Records are SYNTHETIC. Indexes are disposable ``cf-test-*``. Vectors come from the FIXTURE embedder.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import pytest
from opensearchpy import OpenSearch

from contextforge.db.store import RecordStore
from contextforge.ingest import project_pending
from contextforge.retrieval.pipeline import embed_pending
from contextforge.search import lifecycle
from contextforge.search.backend import (
    BackendError,
    MappingDriftError,
    PublicSearchQuery,
)
from contextforge.search.lifecycle import PublishRefused
from contextforge.search.opensearch_backend import OpenSearchBackend
from tests.fakes import FIXTURE_MODEL_KEY, FixtureEmbedder
from tests.helpers import make_doc_stored, make_stored

PUB = "public"


@pytest.fixture
def alias(os_client: OpenSearch) -> Iterator[str]:
    name = f"cf-test-{secrets.token_hex(4)}"
    assert name.startswith("cf-test-")
    yield name
    for v in (2, 3):
        os_client.indices.delete(index=f"{name}-v{v}", params={"ignore_unavailable": "true"})


def apply(store: RecordStore, *recs) -> None:  # type: ignore[no-untyped-def]
    for r in recs:
        assert store.apply(r.draft).outcome.value in {"inserted", "updated"}


def backend(os_client: OpenSearch, alias: str, version: int) -> OpenSearchBackend:
    return OpenSearchBackend(os_client, alias, schema_version=version, model_key=FIXTURE_MODEL_KEY)


def seed(store: RecordStore, os_client: OpenSearch, alias: str) -> tuple[OpenSearchBackend, int]:
    """Phase-1 state: issues indexed in a v2 index that the alias serves. Then docs arrive."""
    apply(store, make_stored(1, "needle issue", "ingress needle"), make_stored(2, "other", "text"))
    v2 = backend(os_client, alias, 2)
    v2.ensure_index()
    summary = project_pending(store, v2)
    assert summary.outcomes == {"indexed": 2} and summary.remaining_pending == 0
    v2.refresh()
    apply(store, make_doc_stored(10, "doc needle", "ingress needle docs", parent="a.md"),
          make_doc_stored(11, "doc two", "more words", parent="b.md"))  # fmt: skip
    return v2, 4


def test_rebuild_validate_publish_then_rollback_and_roll_forward(
    store: RecordStore, os_client: OpenSearch, alias: str
) -> None:
    v2, total = seed(store, os_client, alias)
    before = {r.record_id: (r.content_hash, r.version_seq) for r in store.page_records(None, 100)}
    assert embed_pending(store, FixtureEmbedder()).embedded == total
    v3 = backend(os_client, alias, 3)

    built = lifecycle.build_generation(store, v3, require_vectors=True)
    assert built.created and built.records == total and built.outcomes == {"indexed": total}
    report = lifecycle.validate_generation(store, v3, require_vectors=True)
    assert report.ok and report.pg_records == report.index_docs == total
    assert (report.missing_in_index, report.version_mismatch, report.hash_mismatch) == (0, 0, 0)
    assert report.vectors_present == total and report.vector_field_docs == total

    # Building did NOT publish: the alias still serves v2 and PostgreSQL's projection state is v2's.
    assert lifecycle.alias_targets(os_client, alias) == [v2.index_name]
    assert v2.search_public(PublicSearchQuery(text="needle", limit=10)).total == 1
    assert store.counts()["pending_projection"] == 2  # the 2 docs are not in the served index

    published = lifecycle.publish_generation(v3, report)
    assert published == {"before": [v2.index_name], "after": [v3.index_name]}
    assert lifecycle.reconcile_projection(store, v3) == {
        "unchanged": 0,
        "updated": 4,
    }  # generation recorded
    assert store.counts()["pending_projection"] == 0
    v3.check_index()
    page = v3.search_public(PublicSearchQuery(text="needle", limit=10))
    assert page.index_name == v3.index_name and page.total == 2  # the doc is searchable now
    assert os_client.indices.exists(index=v2.index_name)  # the old generation is KEPT

    # Identity, versions and hashes of the existing records were not touched by any of this.
    after = {r.record_id: (r.content_hash, r.version_seq) for r in store.page_records(None, 100)}
    assert all(after[k] == v for k, v in before.items())

    # Rollback: alias back to v2 (verified against its OWN mapping), lag reported, state reconciled.
    result = lifecycle.rollback_generation(store, v2)
    assert result["alias_after"] == [v2.index_name]
    assert result["lag_vs_postgres"]["missing_in_index"] == 2
    assert result["reconciled"] == {"unchanged": 0, "updated": 4}
    assert store.counts()["pending_projection"] == 2  # honest: the docs are not in the served index
    assert v2.search_public(PublicSearchQuery(text="needle", limit=10)).total == 1
    with pytest.raises(MappingDriftError):  # a v3-configured process fails closed after rollback
        v3.search_public(PublicSearchQuery(text="needle", limit=10))
    assert v2.check_index() is None

    # Roll forward again: a re-build is idempotent (all duplicates) and publishes cleanly.
    again = lifecycle.build_generation(store, v3, require_vectors=True)
    assert again.created is False and again.outcomes == {"duplicate": total}
    rep2 = lifecycle.validate_generation(store, v3, require_vectors=True)
    lifecycle.publish_generation(v3, rep2)
    assert lifecycle.reconcile_projection(store, v3)["updated"] == 4
    assert store.counts()["pending_projection"] == 0


def _doc(store: RecordStore, record_id, rid: str | None = None) -> dict:  # type: ignore[no-untyped-def,type-arg]
    from contextforge.search.mapping import to_document

    rec = next(r for r in store.page_records(None, 100) if r.record_id == record_id)
    doc = to_document(rec)
    doc["indexed_at"] = "2026-01-01T00:00:00Z"
    if rid:
        doc["record_id"] = rid
    return doc


DOC10 = make_doc_stored(10, "x", "y", parent="a.md").record_id  # an indexed documentation section
ISSUE1 = make_stored(1, "x", "y").record_id  # an indexed issue


def tamper_delete(c: OpenSearch, v3: OpenSearchBackend, store: RecordStore) -> None:
    c.delete(index=v3.index_name, id=str(DOC10), refresh=True)


def tamper_hash(c: OpenSearch, v3: OpenSearchBackend, store: RecordStore) -> None:
    c.update(
        index=v3.index_name, id=str(ISSUE1), body={"doc": {"content_hash": "0" * 64}}, refresh=True
    )


def tamper_source_version(c: OpenSearch, v3: OpenSearchBackend, store: RecordStore) -> None:
    c.update(index=v3.index_name, id=str(ISSUE1), body={"doc": {"version_seq": 7}}, refresh=True)


def tamper_engine_version(c: OpenSearch, v3: OpenSearchBackend, store: RecordStore) -> None:
    doc = _doc(store, ISSUE1)  # same body, but written under a different external version
    c.index(
        index=v3.index_name,
        id=str(ISSUE1),
        body=doc,
        version=99,
        version_type="external",
        refresh=True,
    )


def tamper_stray(c: OpenSearch, v3: OpenSearchBackend, store: RecordStore) -> None:
    c.index(
        index=v3.index_name,
        id="stray",
        body=_doc(store, ISSUE1, rid="stray"),
        version=1,
        version_type="external",
        refresh=True,
    )


def tamper_tombstone_flag(c: OpenSearch, v3: OpenSearchBackend, store: RecordStore) -> None:
    c.update(index=v3.index_name, id=str(ISSUE1), body={"doc": {"tombstoned": True}}, refresh=True)


@pytest.mark.parametrize(
    ("tamper", "problem", "rebuild_outcome"),
    [
        (
            tamper_delete,
            "missing from the index",
            "error",
        ),  # gc_deletes keeps the version tombstone
        (
            tamper_hash,
            "content_hash mismatches",
            "error",
        ),  # update API bumps _version: unverifiable
        (tamper_source_version, "version_seq mismatches", "error"),  # newer-looking, unverifiable
        (tamper_engine_version, "engine external-version mismatches", "error"),
        (tamper_stray, "not in PostgreSQL", None),
        (tamper_tombstone_flag, "tombstone mismatches", "error"),
    ],
)
def test_publishing_is_refused_for_every_kind_of_mismatch_and_nothing_is_silently_repaired(
    store: RecordStore,
    os_client: OpenSearch,
    alias: str,
    tamper,
    problem: str,
    rebuild_outcome: str | None,  # type: ignore[no-untyped-def]
) -> None:
    v2, _ = seed(store, os_client, alias)
    embed_pending(store, FixtureEmbedder())
    v3 = backend(os_client, alias, 3)
    lifecycle.build_generation(store, v3, require_vectors=True)
    assert lifecycle.validate_generation(store, v3, require_vectors=True).ok  # clean to start with

    tamper(os_client, v3, store)
    rep = lifecycle.validate_generation(store, v3, require_vectors=True)
    assert not rep.ok and any(problem in p for p in rep.problems), rep.problems
    with pytest.raises(PublishRefused):
        lifecycle.publish_generation(v3, rep)
    assert lifecycle.alias_targets(os_client, alias) == [
        v2.index_name
    ]  # the served index is untouched

    # Re-running the build does not paper over it: the engine's version rule surfaces the damage
    # (conflict/error), the generation stays unpublishable, and PostgreSQL is never modified.
    again = lifecycle.build_generation(store, v3)
    if rebuild_outcome is not None:
        assert again.outcomes.get(rebuild_outcome, 0) >= 1, again.outcomes
    assert not lifecycle.validate_generation(store, v3, require_vectors=True).ok


def test_out_of_scope_or_acl_drift_in_the_index_blocks_publication(
    store: RecordStore, os_client: OpenSearch, alias: str
) -> None:
    seed(store, os_client, alias)
    embed_pending(store, FixtureEmbedder())
    v3 = backend(os_client, alias, 3)
    lifecycle.build_generation(store, v3, require_vectors=True)
    victim = make_stored(1, "x", "y").record_id
    os_client.update(
        index=v3.index_name,
        id=str(victim),
        body={"doc": {"acl_principals": ["user:alice"]}},
        refresh=True,
    )
    rep = lifecycle.validate_generation(store, v3, require_vectors=True)
    assert rep.out_of_scope_docs == 1 and not rep.ok
    with pytest.raises(PublishRefused, match="corpus/visibility/ACL"):
        lifecycle.publish_generation(v3, rep)


def test_partial_vector_coverage_is_refused_for_a_vector_generation(
    store: RecordStore, os_client: OpenSearch, alias: str
) -> None:
    seed(store, os_client, alias)
    embed_pending(store, FixtureEmbedder(), max_records=2)  # only some records have vectors
    v3 = backend(os_client, alias, 3)
    with pytest.raises(BackendError, match="no current embedding"):
        lifecycle.build_generation(store, v3, require_vectors=True)
    lifecycle.build_generation(store, v3, require_vectors=False)  # explicit lexical-only escape
    rep = lifecycle.validate_generation(store, v3, require_vectors=True)
    assert (
        not rep.ok
        and rep.vectors_missing == 2
        and "no vector in the index" in " ".join(rep.problems)
    )
    assert lifecycle.validate_generation(
        store, v3, require_vectors=False
    ).ok  # coverage is separate


def test_a_report_for_another_index_cannot_publish_this_one(
    store: RecordStore, os_client: OpenSearch, alias: str
) -> None:
    v2, _ = seed(store, os_client, alias)
    embed_pending(store, FixtureEmbedder())
    v3 = backend(os_client, alias, 3)
    lifecycle.build_generation(store, v3)
    rep_v2 = lifecycle.validate_generation(store, v2, require_vectors=False)
    with pytest.raises(PublishRefused, match="different index"):
        lifecycle.publish_generation(v3, rep_v2)


def test_project_pending_holds_back_records_without_vectors_and_never_loses_them(
    store: RecordStore, os_client: OpenSearch, alias: str
) -> None:
    apply(store, make_doc_stored(1, "a", "alpha"), make_doc_stored(2, "b", "beta"))
    v3 = backend(os_client, alias, 3)
    v3.ensure_index()
    embed_pending(store, FixtureEmbedder(), max_records=1)
    s = project_pending(store, v3)
    assert s.attempted == 1 and s.held_back_no_vector == 1 and s.remaining_pending == 1
    embed_pending(store, FixtureEmbedder())
    s2 = project_pending(store, v3)
    assert s2.outcomes == {"indexed": 1} and s2.remaining_pending == 0
    v3.refresh()
    assert v3.vector_coverage() == (2, 2)
    lexical_only = project_pending(store, v3, allow_missing_vectors=True)
    assert lexical_only.attempted == 0  # nothing left


def test_a_tombstoned_record_is_projected_without_a_vector_and_is_not_searchable(
    store: RecordStore, os_client: OpenSearch, alias: str
) -> None:
    from datetime import UTC, datetime, timedelta

    rec = make_doc_stored(1, "gone", "alpha")
    apply(store, rec)
    embed_pending(store, FixtureEmbedder())
    v3 = backend(os_client, alias, 3)
    v3.ensure_index()
    project_pending(store, v3)
    store.tombstone(PUB, rec.draft.source_id, datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=1))
    s = project_pending(store, v3)  # a tombstone needs no vector and must still be projected
    assert s.outcomes == {"indexed": 1} and s.held_back_no_vector == 0
    v3.refresh()
    assert v3.search_public(PublicSearchQuery(text="alpha", limit=5)).hits == []


def test_a_planted_same_version_different_hash_document_is_a_conflict_not_a_duplicate(
    store: RecordStore, os_client: OpenSearch, alias: str
) -> None:
    seed(store, os_client, alias)
    embed_pending(store, FixtureEmbedder())
    v3 = backend(os_client, alias, 3)
    v3.create_generation()
    planted = _doc(store, ISSUE1)
    planted["content_hash"] = "0" * 64  # same version_seq (1), different payload hash
    os_client.index(
        index=v3.index_name,
        id=str(ISSUE1),
        body=planted,
        version=1,
        version_type="external",
        refresh=True,
    )
    built = lifecycle.build_generation(store, v3)
    assert built.outcomes.get("conflict") == 1 and built.outcomes.get("indexed") == 3
    rep = lifecycle.validate_generation(store, v3, require_vectors=False)
    assert not rep.ok and rep.hash_mismatch == 1 and rep.engine_version_mismatch == 0
    with pytest.raises(PublishRefused):
        lifecycle.publish_generation(v3, rep)
