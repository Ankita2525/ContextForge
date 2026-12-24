"""The publication gate against REAL PostgreSQL (the disposable ``contextforge_test`` database).

Records are SYNTHETIC, written through the normal write path on the allowlisted repo names so the
public-eligibility predicate accepts them. Nothing here touches the development database.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from contextforge import publication as pub
from contextforge.db.store import RecordStore
from contextforge.domain import RecordDraft
from tests.helpers import make_doc_stored


def draft(
    n: int, content: str, *, repo: str = "fastapi/fastapi", parent: str | None = None
) -> RecordDraft:
    base = make_doc_stored(
        n, f"Page › Section {n}", content, parent=parent or f"g/{n}.md", repo=repo
    ).draft
    extra: dict[str, Any] = {**base.extra, "page_title": "Page", "heading_path": ["Page", f"S{n}"]}
    return base.model_copy(update={"extra": extra})


def test_export_reads_one_snapshot_and_skips_tombstoned_records(store: RecordStore) -> None:
    for n in (1, 2, 3):
        store.apply(draft(n, f"synthetic body number {n}"))
    store.apply(draft(4, "not allowlisted", repo="example/docs"))
    gone = draft(5, "deleted upstream")
    store.apply(gone)
    store.tombstone(gone.corpus_id, gone.source_id, datetime(2026, 6, 1, tzinfo=UTC))

    records = pub.read_documentation_records(store.conn)
    ids = {r.draft.source_id for r in records}
    assert gone.source_id not in ids  # a deleted page can never reach the export
    sel = pub.select_publishable(records)
    assert len(sel.publishable) == 3
    assert sel.refused == 1  # the non-allowlisted record
    export = pub.build_export(sel, source_snapshots=pub.source_snapshots(sel.publishable))
    assert pub.verify_export(export) == []
    assert export["counts"]["sections"] == 3


def test_export_is_stable_across_runs_and_changes_when_content_changes(store: RecordStore) -> None:
    for n in (1, 2):
        store.apply(draft(n, f"synthetic body {n}"))

    def build() -> bytes:
        sel = pub.select_publishable(pub.read_documentation_records(store.conn))
        return pub.canonical_json(
            pub.build_export(sel, source_snapshots=pub.source_snapshots(sel.publishable))
        )

    first = build()
    assert build() == first
    # a real refresh re-versions EVERY page of the source to the new commit
    for n in (1, 2):
        store.apply(refreshed(n, f"synthetic body {n}" + (" edited upstream" if n == 2 else "")))
    assert build() != first


def refreshed(n: int, content: str) -> RecordDraft:
    return draft(n, content).model_copy(
        update={
            "source_updated_at": datetime(2026, 2, 1, tzinfo=UTC),
            "source_version": "git:" + "a" * 40 + f":blob:{n:040d}:chunker1",
        }
    )


def test_a_half_refreshed_source_is_refused(store: RecordStore) -> None:
    store.apply(draft(1, "synthetic body 1"))
    store.apply(draft(2, "synthetic body 2"))
    store.apply(refreshed(2, "synthetic body 2 edited"))  # page 1 still at the old snapshot
    sel = pub.select_publishable(pub.read_documentation_records(store.conn))
    try:
        pub.source_snapshots(sel.publishable)
    except pub.PublicationError as exc:
        assert "two snapshot commit times" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("a mixed snapshot must not be exportable")


def test_the_snapshot_read_is_read_only(store: RecordStore) -> None:
    store.apply(draft(1, "synthetic"))
    before = store.conn.execute("SELECT count(*) AS n FROM records").fetchone()
    pub.read_documentation_records(store.conn)
    after = store.conn.execute("SELECT count(*) AS n FROM records").fetchone()
    assert before == after
    assert store.conn.info.transaction_status.name == "IDLE"  # no transaction left open
