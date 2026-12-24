"""REAL PostgreSQL + REAL OpenSearch: reconciliation, deletion semantics and source safety.

Disposable index / ``*_test`` database. Documentation snapshots here are a CONTROLLED SOURCE
SIMULATOR (real local git repositories built by the tests): they are labelled synthetic and are
never mixed with the genuine pinned documentation.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from contextforge.connectors.git_docs import GitDocsError, LicenseChanged
from contextforge.db.store import RecordStore
from contextforge.ingest import BulkDeleteRefused, ingest_git_docs, ingest_github_issues
from contextforge.reconcile import reconcile
from contextforge.retrieval.service import EmbedderProvider
from contextforge.search import lifecycle
from contextforge.search.mapping import to_document
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.sources import get_github_source
from contextforge.worker import IndexingWorker, WorkerConfig
from tests.fakes import FIXTURE_MODEL_KEY, FixtureEmbedder
from tests.helpers import (
    FakeGitHub,
    make_doc_stored,
    make_git_snapshot,
    serve_feed,
    synthetic_issue,
)
from tests.integration.rig import FAST, PUB, Rig
from tests.integration.test_outbox_pg import events, newer, rid
from tests.integration.test_phase2_pg import doc_draft

SRC = get_github_source("fastapi/fastapi")


def page(title: str, word: str, n: int = 6) -> bytes:
    return (
        f"# {title}\n\n".encode()
        + (f"{word} paragraph of enough words to be a real section. " * n).encode()
    )


def worker_for(rig: Rig) -> IndexingWorker:
    return IndexingWorker(
        rig.dsn, rig.backend, EmbedderProvider(lambda: FixtureEmbedder()), WorkerConfig(outbox=FAST)
    )


# ======================================================================== reconcile classes
def seeded(rig: Rig, n: int = 6) -> list[uuid.UUID]:
    for i in range(1, n + 1):
        rig.store.apply(doc_draft(i, f"alpha{i} common words"))
    worker_for(rig).drain()
    rig.backend.refresh()
    assert rig.validate().ok
    return [rid(rig.store, i) for i in range(1, n + 1)]


def test_a_consistent_index_reconciles_clean_and_verifies_bookkeeping(rig: Rig) -> None:
    seeded(rig)
    rep = reconcile(rig.store, rig.backend)
    assert rep.clean and rep.scanned == 6 and rep.ok == 6 and rep.enqueued == 0
    assert reconcile(rig.store, rig.backend, repair=False).clean


def test_missing_and_stale_versions_are_repaired_through_verified_events(rig: Rig) -> None:
    ids = seeded(rig)
    rig.os_client.indices.put_settings(
        index=rig.backend.index_name, body={"index.gc_deletes": "0ms"}
    )
    rig.os_client.delete(index=rig.backend.index_name, id=str(ids[0]), refresh=True)  # missing
    rig.store.apply(
        newer(2, 2, "alpha2 changed")
    )  # stale: the change event is dropped (simulated loss)
    rig.store.conn.execute(
        "DELETE FROM index_outbox WHERE record_id=%s AND version_seq=2", (ids[1],)
    )
    import time

    time.sleep(1.2)
    rig.os_client.indices.refresh(index=rig.backend.index_name)
    rep = reconcile(rig.store, rig.backend)
    assert rep.findings == {"missing": 1, "stale": 1} and rep.enqueued == 2
    assert rep.requires_rebuild == 0 and rep.quarantined == 0
    assert (
        reconcile(rig.store, rig.backend).enqueued == 0
    )  # idempotent: live events are not duplicated
    s = worker_for(rig).drain()
    assert s.done == 2 and s.dead == 0
    assert rig.validate().ok and reconcile(rig.store, rig.backend, repair=False).clean
    assert rig.doc(2)["_source"]["content"] == "alpha2 changed"


def test_defects_a_retry_cannot_fix_are_reported_as_requiring_rebuild_and_never_papered_over(
    rig: Rig,
) -> None:
    ids = seeded(rig)
    idx = rig.backend.index_name
    rig.os_client.update(
        index=idx, id=str(ids[0]), body={"doc": {"content_hash": "0" * 64}}, refresh=True
    )
    rig.os_client.update(
        index=idx, id=str(ids[1]), body={"doc": {"acl_principals": ["user:alice"]}}, refresh=True
    )
    rig.os_client.update(
        index=idx, id=str(ids[2]), body={"doc": {"embedding_model": "x"}}, refresh=True
    )
    rig.os_client.update(
        index=idx, id=str(ids[3]), body={"doc": {"tombstoned": True}}, refresh=True
    )
    rep = reconcile(rig.store, rig.backend)
    # partial updates also bump the engine's version, so every case reads as unverifiable metadata
    assert rep.requires_rebuild == 4 and rep.enqueued == 0 and rep.quarantined == 0
    assert set(rep.findings) <= {
        "engine_version",
        "hash_conflict",
        "scope_mismatch",
        "vector_mismatch",
        "tombstone_mismatch",
    }
    assert not rep.clean and rep.as_dict()["requires_rebuild"] == 4
    assert events(rig.store, status="pending") == []  # nothing was queued: a retry could not help
    # The designed repair: a fresh generation that validates against PostgreSQL before publication.
    gen2 = OpenSearchBackend(
        rig.os_client, rig.backend.alias, model_key=FIXTURE_MODEL_KEY, generation=2
    )
    try:
        assert not lifecycle.validate_generation(rig.store, rig.backend, require_vectors=True).ok
        r = lifecycle.build_validate_publish(rig.store, gen2, require_vectors=True, publish=True)
        assert r["validation"].ok and reconcile(rig.store, gen2, repair=False).clean
    finally:
        rig.os_client.indices.delete(index=gen2.index_name, params={"ignore_unavailable": "true"})


def test_unknown_and_newer_index_documents_are_quarantined_in_the_report_not_touched(
    rig: Rig,
) -> None:
    ids = seeded(rig, 3)
    idx = rig.backend.index_name
    ghost = make_doc_stored(77, "ghost", "never ingested")  # not in the authority
    doc = to_document(ghost)
    doc["indexed_at"] = "2026-01-01T00:00:00Z"
    rig.os_client.index(
        index=idx,
        id=str(ghost.record_id),
        body=doc,
        version=1,
        version_type="external",
        refresh=True,
    )
    ahead = rig.os_client.get(index=idx, id=str(ids[0]))["_source"]
    ahead["version_seq"] = 9
    rig.os_client.index(
        index=idx, id=str(ids[0]), body=ahead, version=9, version_type="external", refresh=True
    )
    rep = reconcile(rig.store, rig.backend)
    assert rep.findings == {"ahead": 1, "unexpected": 1} and rep.quarantined == 2
    assert rep.unexpected_sample == [str(ghost.record_id)] and rep.enqueued == 0
    assert rig.os_client.get(index=idx, id=str(ghost.record_id))["_version"] == 1  # still there
    assert rig.os_client.get(index=idx, id=str(ids[0]))["_version"] == 9  # not overwritten
    assert not events(rig.store, status="pending")  # and no work was generated against them
    worker_for(rig).drain()
    assert rig.os_client.get(index=idx, id=str(ids[0]))["_version"] == 9


def test_reconciliation_is_bounded_resumable_and_idempotent(rig: Rig) -> None:
    ids = seeded(rig, 6)
    rig.os_client.indices.put_settings(
        index=rig.backend.index_name, body={"index.gc_deletes": "0ms"}
    )
    for i in (ids[0], ids[3], ids[5]):
        rig.os_client.delete(index=rig.backend.index_name, id=str(i), refresh=True)
    import time

    time.sleep(1.2)
    rig.os_client.indices.refresh(index=rig.backend.index_name)
    first = reconcile(rig.store, rig.backend, limit=2, max_batches=1, unexpected=False)
    assert first.scanned == 2 and first.next_after is not None  # bounded; says where to resume
    rest = reconcile(
        rig.store, rig.backend, limit=2, after=uuid.UUID(first.next_after), unexpected=False
    )
    assert rest.scanned == 4 and rest.next_after is None
    assert first.findings["missing"] + rest.findings["missing"] == 3
    again = reconcile(rig.store, rig.backend)
    assert (
        again.findings["missing"] == 3 and again.enqueued == 0
    )  # same findings, no duplicate work
    worker_for(rig).drain()
    assert reconcile(rig.store, rig.backend, repair=False).clean and rig.validate().ok


def test_reconcile_corrects_stale_bookkeeping_but_never_overwrites_a_newer_worker_ack(
    rig: Rig,
) -> None:
    ids = seeded(rig, 2)
    rig.store.set_projection(ids[0], None)  # bookkeeping lost (e.g. restored database)
    rep = reconcile(rig.store, rig.backend)
    assert rep.clean and rep.bookkeeping_fixed == 1
    r = rig.store.get_by_id(ids[0])
    assert r is not None and (r.indexed_version_seq, r.indexed_index) == (1, rig.backend.index_name)
    # a compare-and-set based on an out-of-date observation is refused
    assert rig.store.set_projection(ids[1], None, expect=5) is False
    assert rig.store.get_by_id(ids[1]).indexed_version_seq == 1  # type: ignore[union-attr]


# ======================================================================== pinned-docs deletions
def snap(tmp_path: Path, name: str, files: dict[str, bytes], date: str, **kw: Any) -> Any:
    d = tmp_path / name
    d.mkdir()
    return make_git_snapshot(d, files, commit_date=date, **kw)


def active(store: RecordStore, key: str) -> set[str]:
    return {r.draft.extra["path"] for r in store.all_for_source(PUB, key) if not r.tombstoned}


A = {
    "docs/a.md": page("A", "alpha"),
    "docs/b.md": page("B", "beta"),
    "docs/c.md": page("C", "gamma"),
    "docs/d.md": page("D", "delta"),
    "docs/e.md": page("E", "eps"),
}


def test_a_complete_newer_snapshot_tombstones_removed_pages_and_the_worker_propagates_it(
    rig: Rig, tmp_path: Path
) -> None:
    s1, c1 = snap(tmp_path, "s1", A, "2026-03-01T00:00:00+00:00")
    ingest_git_docs(rig.store, s1, c1, download=False)
    worker_for(rig).drain()
    assert rig.hits("gamma")  # searchable before the deletion
    kept = {k: v for k, v in A.items() if k != "docs/c.md"}
    s2, c2 = snap(tmp_path, "s2", kept, "2026-04-01T00:00:00+00:00")
    out = ingest_git_docs(rig.store, s2, c2, download=False, reconcile_deletions=True)
    assert out.absent_from_snapshot > 0 and out.tombstoned_absent == out.absent_from_snapshot
    assert active(rig.store, s2.source_key) == {"docs/a.md", "docs/b.md", "docs/d.md", "docs/e.md"}
    assert {e["event_type"] for e in events(rig.store, status="pending")} >= {"tombstone"}
    st = rig.store.get_sync_state(PUB, s2.source_key)
    assert st is not None and st.last_run["tombstoned_absent"] == out.tombstoned_absent
    worker_for(rig).drain()
    assert rig.validate().ok and rig.hits("gamma") == []  # gone from search, durable as tombstones
    gone = [r for r in rig.store.all_for_source(PUB, s2.source_key) if r.tombstoned]
    assert gone and all(r.draft.content == "" for r in gone)
    # replaying the older snapshot can neither resurrect it nor regress anything
    with pytest.raises(GitDocsError, match="older snapshot"):
        ingest_git_docs(rig.store, s1, c1, download=False, reconcile_deletions=True)
    # a still-newer snapshot that restores the page is a legitimately newer source revision
    s3, c3 = snap(tmp_path, "s3", A, "2026-05-01T00:00:00+00:00")
    out3 = ingest_git_docs(rig.store, s3, c3, download=False, reconcile_deletions=True)
    assert out3.applied.get("updated", 0) >= 1 and "docs/c.md" in active(rig.store, s3.source_key)
    worker_for(rig).drain()
    assert rig.validate().ok and rig.hits("gamma")


def test_without_the_flag_absent_records_are_reported_never_deleted(
    rig: Rig, tmp_path: Path
) -> None:
    s1, c1 = snap(tmp_path, "s1", A, "2026-03-01T00:00:00+00:00")
    ingest_git_docs(rig.store, s1, c1, download=False)
    s2, c2 = snap(
        tmp_path,
        "s2",
        {k: v for k, v in A.items() if k != "docs/c.md"},
        "2026-04-01T00:00:00+00:00",
    )
    out = ingest_git_docs(rig.store, s2, c2, download=False)
    assert out.absent_from_snapshot > 0 and out.tombstoned_absent == 0
    assert "docs/c.md" in active(rig.store, s2.source_key)


def test_deletion_requires_a_strictly_newer_complete_snapshot(rig: Rig, tmp_path: Path) -> None:
    s1, c1 = snap(tmp_path, "s1", A, "2026-03-01T00:00:00+00:00")
    ingest_git_docs(rig.store, s1, c1, download=False)
    # same commit time, fewer pages (a different tree): not strictly newer -> refuse, delete nothing
    s2, c2 = snap(
        tmp_path,
        "s2",
        {k: v for k, v in A.items() if k != "docs/c.md"},
        "2026-03-01T00:00:00+00:00",
    )
    with pytest.raises(GitDocsError, match="strictly newer"):
        ingest_git_docs(rig.store, s2, c2, download=False, reconcile_deletions=True)
    assert "docs/c.md" in active(rig.store, s2.source_key)


def test_pages_that_could_not_be_read_are_unknown_not_deleted(rig: Rig, tmp_path: Path) -> None:
    s1, c1 = snap(tmp_path, "s1", A, "2026-03-01T00:00:00+00:00")
    ingest_git_docs(rig.store, s1, c1, download=False)
    files = {k: v for k, v in A.items() if k not in {"docs/c.md", "docs/d.md", "docs/e.md"}}
    files["docs/c.md"] = b"x " * 20_000  # now over the size bound -> unreadable, NOT deleted
    files["docs/e.md"] = b"\xff\xfe not utf-8"  # undecodable -> unknown
    s2, c2 = snap(
        tmp_path, "s2", files, "2026-04-01T00:00:00+00:00", symlinks={"docs/d.md": "/etc/hosts"}
    )
    out = ingest_git_docs(
        rig.store, s2, c2, download=False, reconcile_deletions=True, max_delete_fraction=1.0
    )
    assert out.deletion_withheld > 0 and out.tombstoned_absent == 0
    assert {"docs/c.md", "docs/d.md", "docs/e.md"} <= active(rig.store, s2.source_key)  # all kept


def test_the_circuit_breaker_refuses_a_mass_deletion_and_deletes_nothing(
    rig: Rig, tmp_path: Path
) -> None:
    s1, c1 = snap(tmp_path, "s1", A, "2026-03-01T00:00:00+00:00")
    ingest_git_docs(rig.store, s1, c1, download=False)
    s2, c2 = snap(
        tmp_path, "s2", {"docs/a.md": A["docs/a.md"]}, "2026-04-01T00:00:00+00:00"
    )  # 80% gone
    before = rig.store.get_sync_state(PUB, s2.source_key)
    with pytest.raises(BulkDeleteRefused):
        ingest_git_docs(rig.store, s2, c2, download=False, reconcile_deletions=True)
    assert not [r for r in rig.store.all_for_source(PUB, s2.source_key) if r.tombstoned]
    assert rig.store.get_sync_state(PUB, s2.source_key) == before  # checkpoint not advanced either
    out = ingest_git_docs(
        rig.store, s2, c2, download=False, reconcile_deletions=True, max_delete_fraction=0.9
    )
    assert out.tombstoned_absent > 0  # an explicit, deliberate override is possible


def test_a_licence_change_or_a_failed_download_deletes_nothing(rig: Rig, tmp_path: Path) -> None:
    from dataclasses import replace

    s1, c1 = snap(tmp_path, "s1", A, "2026-03-01T00:00:00+00:00")
    ingest_git_docs(rig.store, s1, c1, download=False)
    with pytest.raises(LicenseChanged):
        ingest_git_docs(
            rig.store,
            replace(s1, license_blob_sha="0" * 40),
            c1,
            download=False,
            reconcile_deletions=True,
        )
    with pytest.raises(GitDocsError):  # snapshot not present and no --download: nothing to compare
        ingest_git_docs(rig.store, s1, tmp_path / "empty", download=False, reconcile_deletions=True)
    assert active(rig.store, s1.source_key) == {
        "docs/" + n for n in ("a.md", "b.md", "c.md", "d.md", "e.md")
    }  # unchanged


# ======================================================================== GitHub never deletes
def test_a_limited_failed_or_404_github_listing_never_tombstones_anything(rig: Rig) -> None:
    from tests.integration.test_ingest_pg import cfg

    settings = cfg(rig.dsn)
    gh = FakeGitHub()
    feed = [synthetic_issue(n, f"2026-03-0{n}T00:00:00Z") for n in (1, 2, 3)]
    serve_feed(gh, feed, per_page=100)
    assert ingest_github_issues(settings, rig.store, SRC, transport=gh.transport()).status == "ok"
    before = {
        r.draft.source_id: (r.version_seq, r.tombstoned)
        for r in rig.store.all_for_source(PUB, SRC.source_key)
    }
    assert len(before) == 3
    for mutate in ("drop_issue", "repo_404", "mid_run_500"):
        gh2 = FakeGitHub()
        items = [f for f in feed if f["number"] != 2] if mutate == "drop_issue" else feed
        serve_feed(gh2, items, per_page=1 if mutate == "mid_run_500" else 100)
        if mutate == "repo_404":
            gh2.repo_status = 404
        if mutate == "mid_run_500":
            inner = gh2.responder

            def boom(req: Any, inner: Any = inner) -> Any:
                import httpx

                if req.url.path.endswith("/issues") and req.url.params.get("page") == "2":
                    return httpx.Response(500)
                return inner(req)

            gh2.responder = boom
        ingest_github_issues(
            settings, rig.store, SRC, transport=gh2.transport(), sleep=lambda s: None
        )
        after = {
            r.draft.source_id: (r.version_seq, r.tombstoned)
            for r in rig.store.all_for_source(PUB, SRC.source_key)
        }
        assert after == before, mutate  # no issue was removed, tombstoned or re-versioned
    assert not events(rig.store, event_type="tombstone")
