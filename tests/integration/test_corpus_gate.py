"""REAL PostgreSQL + REAL OpenSearch: the evaluation corpus identity gate.

Disposable test database and ``cf-test-*`` index only; documentation is SYNTHETIC (a real local git
repository); vectors come from the labelled FIXTURE embedder. Nothing touches the genuine corpus.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from opensearchpy import OpenSearch

from contextforge.db.store import RecordStore
from contextforge.evaluation import corpus_identity as ci
from contextforge.ingest import ingest_git_docs, project_pending
from contextforge.retrieval.pipeline import embed_pending
from contextforge.search.opensearch_backend import OpenSearchBackend
from tests.fakes import FIXTURE_MODEL_KEY, FixtureEmbedder
from tests.helpers import make_doc_stored, make_git_snapshot

KEY = FIXTURE_MODEL_KEY
PAGE_A = b"# Alpha\n\n" + b"Alpha page paragraph with enough words to be a real section. " * 6
PAGE_B = b"# Beta\n\n" + b"Beta page paragraph with different words, also a real section. " * 6


def load_corpus(store: RecordStore, tmp_path: Path, backend: OpenSearchBackend):  # type: ignore[no-untyped-def]
    src, cache = make_git_snapshot(tmp_path, {"docs/a.md": PAGE_A, "docs/b.md": PAGE_B})
    ingest_git_docs(store, src, cache, download=False)
    embed_pending(store, FixtureEmbedder())
    project_pending(store, backend)
    backend.refresh()
    return src


def ident(store: RecordStore, backend: OpenSearchBackend) -> ci.CorpusIdentity:
    return ci.compute_identity(store, backend, KEY)


def one_section(store: RecordStore):  # type: ignore[no-untyped-def]
    return next(r for r in ci.eligible_authority(store) if r.draft.extra["path"] == "docs/a.md")


def refresh_all(store: RecordStore, backend: OpenSearchBackend) -> None:
    embed_pending(store, FixtureEmbedder())
    project_pending(store, backend)
    backend.refresh()


def test_a_consistent_corpus_has_a_deterministic_identity_with_actual_topology(
    store: RecordStore, fx_backend: OpenSearchBackend, tmp_path: Path
) -> None:
    load_corpus(store, tmp_path, fx_backend)
    a, b = ident(store, fx_backend), ident(store, fx_backend)
    assert a.comparable() == b.comparable() and len(a.authority_sha256) == 64
    assert a.eligible_records >= 2 and a.eligible_documents == 2
    assert a.alias_targets == [fx_backend.index_name]
    assert a.topology["number_of_nodes"] >= 1 and a.topology["status"] in {"green", "yellow"}
    ci.require_matches(a, {"identity": a.comparable()})  # reproduces itself


def test_identity_is_reproducible_from_the_pinned_snapshot_alone(
    store: RecordStore, fx_backend: OpenSearchBackend, tmp_path: Path
) -> None:
    (tmp_path / "x").mkdir()
    src = load_corpus(store, tmp_path / "x", fx_backend)
    first = ci.authority_lines(ci.eligible_authority(store), KEY)
    store._conn.execute("TRUNCATE records, record_versions, record_conflicts, sync_state CASCADE")
    ingest_git_docs(
        store, src, tmp_path / "x" / "cache", download=False
    )  # same pin, fresh database
    assert (
        ci.authority_lines(ci.eligible_authority(store), KEY) == first
    )  # no model, no index needed


def test_a_changed_record_under_an_unchanged_checkpoint_fails_the_gate(
    store: RecordStore, fx_backend: OpenSearchBackend, tmp_path: Path
) -> None:
    src = load_corpus(store, tmp_path, fx_backend)
    frozen = {"identity": ident(store, fx_backend).comparable()}
    before_state = store.get_sync_state("public", src.source_key)
    rec = one_section(store)
    changed = rec.draft.model_copy(
        update={
            "content": rec.draft.content + " An edit that no checkpoint knows about.",
            "source_version": rec.draft.source_version + "-edit",
            "source_updated_at": rec.draft.source_updated_at.replace(year=2027),  # type: ignore[union-attr]
        }
    )
    assert store.apply(changed).outcome.value == "updated"
    assert store.get_sync_state("public", src.source_key) == before_state  # checkpoint untouched
    # (a) authority moved ahead of the index and the vector cache: inconsistent, no identity at all
    with pytest.raises(ci.CorpusDrift) as err:
        ident(store, fx_backend)
    assert "version_seq mismatches" in str(err.value) and "without a current embedding" in str(
        err.value
    )
    # (b) after re-projecting, the corpus is consistent again but is NOT the frozen corpus
    refresh_all(store, fx_backend)
    with pytest.raises(ci.CorpusDrift, match="authority_sha256"):
        ci.require_matches(ident(store, fx_backend), frozen)


@pytest.mark.parametrize("tamper", ["hash", "delete", "stray", "vector_model", "alias"])
def test_index_drift_with_an_unchanged_authority_fails_the_gate(
    store: RecordStore,
    fx_backend: OpenSearchBackend,
    os_client: OpenSearch,
    tmp_path: Path,
    tamper: str,
) -> None:
    load_corpus(store, tmp_path, fx_backend)
    ident(store, fx_backend)  # consistent to begin with
    rec = one_section(store)
    idx = fx_backend.index_name
    if tamper == "hash":
        os_client.update(
            index=idx, id=str(rec.record_id), body={"doc": {"content_hash": "0" * 64}}, refresh=True
        )
        expect = "hash mismatches"
    elif tamper == "delete":
        os_client.delete(index=idx, id=str(rec.record_id), refresh=True)
        expect = "missing from the index"
    elif tamper == "stray":
        from contextforge.search.mapping import to_document

        ghost = make_doc_stored(99, "ghost", "never ingested")
        doc = to_document(ghost)
        doc["indexed_at"] = "2026-01-01T00:00:00Z"
        os_client.index(
            index=idx,
            id=str(ghost.record_id),
            body=doc,
            version=1,
            version_type="external",
            refresh=True,
        )
        expect = "no eligible record"
    elif tamper == "vector_model":
        os_client.update(
            index=idx,
            id=str(rec.record_id),
            body={"doc": {"embedding_model": "other@1"}},
            refresh=True,
        )
        expect = "embedding model"
    else:
        os_client.indices.update_aliases(
            body={"actions": [{"remove": {"index": idx, "alias": fx_backend.alias}}]}
        )
        expect = "resolves to"
    with pytest.raises(ci.CorpusDrift) as err:
        ident(store, fx_backend)
    assert expect in str(err.value)


def test_a_corpus_that_changes_during_a_run_invalidates_the_run(
    store: RecordStore, fx_backend: OpenSearchBackend, tmp_path: Path
) -> None:
    load_corpus(store, tmp_path, fx_backend)

    def mutate_midway() -> str:
        rec = one_section(store)
        newer = rec.draft.model_copy(
            update={
                "content": rec.draft.content + " changed mid-run",
                "source_version": rec.draft.source_version + "-mid",
                "source_updated_at": rec.draft.source_updated_at.replace(year=2027),  # type: ignore[union-attr]
            }
        )
        store.apply(newer)
        refresh_all(store, fx_backend)  # consistent again, but a different corpus
        return "ran"

    with pytest.raises(ci.CorpusDrift, match="changed while the evaluation was running"):
        ci.stable_identity(store, fx_backend, KEY, mutate_midway)
    done = ci.stable_identity(store, fx_backend, KEY, lambda: "quiet")  # a stable corpus passes
    assert done[1] == "quiet"


def test_scope_is_documentation_only_issues_and_restricted_documents_do_not_matter(
    store: RecordStore, fx_backend: OpenSearchBackend, tmp_path: Path
) -> None:
    from tests.helpers import make_stored

    load_corpus(store, tmp_path, fx_backend)
    base = ident(store, fx_backend).comparable()
    issue = make_stored(7, "an issue", "issue text")
    store.apply(issue.draft)
    box = make_doc_stored(5, "sandbox doc", "x", corpus_id="sandbox", visibility="restricted")
    store.apply(box.draft)
    refresh_all(store, fx_backend)
    assert ident(store, fx_backend).comparable() == base  # unrelated records cannot move the gate
