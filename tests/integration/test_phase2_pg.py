"""REAL PostgreSQL: migration 0003, the derived embedding cache, doc-snapshot ingest.

Embeddings here come from the labelled FIXTURE embedder (deterministic, no weights). Documentation
content is SYNTHETIC (built into a real local git repository by tests/helpers.py).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import psycopg
import pytest

from contextforge.connectors.git_docs import GitDocsError
from contextforge.db.migrate import migrate_down_latest, migrate_up
from contextforge.db.store import ApplyOutcome, EmbeddingRow, RecordStore
from contextforge.domain import RecordDraft, SourceType
from contextforge.ingest import ingest_git_docs
from contextforge.retrieval.embeddings import (
    EmbeddedText,
    EmbeddingError,
    input_fingerprint,
    pack_vector,
    passage_text,
)
from contextforge.retrieval.pipeline import embed_pending
from tests.fakes import FIXTURE_MODEL_KEY, FixtureEmbedder
from tests.helpers import make_git_snapshot
from tests.unit.test_domain import draft

PUB = "public"
T0 = datetime(2026, 1, 1, tzinfo=UTC)
GOOD_PAGE = b"# Guide\n\n" + b"A paragraph with enough words to be kept as a section. " * 6
OTHER_PAGE = b"# Other\n\n" + b"Different words, also long enough to be its own section. " * 6


def doc_draft(n: int, text: str = "body", version: str = "v1", ts: datetime = T0) -> RecordDraft:
    return RecordDraft(
        source_id=f"doc_section:example/docs:docs/p{n}.md#a",
        source_key="gitdocs:example/docs",
        source_type=SourceType.DOC_SECTION,
        source_url="https://github.com/example/docs/blob/" + "a" * 40 + f"/docs/p{n}.md",
        title=f"Page {n}",
        content=text,
        source_updated_at=ts,
        source_version=version,
        repository_license_spdx="MIT",
        repository_license_url="https://github.com/example/docs/blob/x/LICENSE",
        attribution="[SYNTHETIC FIXTURE]",
        extra={"repo": "example/docs", "parent_id": f"doc:example/docs:docs/p{n}.md"},
    )


# --------------------------------------------------------------------------- migration 0003
def test_doc_sections_are_stored_and_the_v2_source_type_check_is_replaced(
    store: RecordStore,
) -> None:
    assert store.apply(doc_draft(1)).outcome is ApplyOutcome.INSERTED
    rec = store.get(PUB, "doc_section:example/docs:docs/p1.md#a")
    assert rec is not None and rec.draft.source_type is SourceType.DOC_SECTION
    with pytest.raises(psycopg.errors.CheckViolation):
        store._conn.execute(
            "UPDATE records SET source_type='newsletter' WHERE record_id=%s", (rec.record_id,)
        )


def test_migration_0003_down_refuses_while_doc_sections_exist_and_is_atomic(
    store: RecordStore,
) -> None:
    store.apply(doc_draft(1))
    rec = store.get(PUB, "doc_section:example/docs:docs/p1.md#a")
    assert rec is not None
    store.save_embedding(
        EmbeddingRow(
            rec.record_id,
            "m@1",
            "f" * 64,
            1,
            rec.content_hash,
            4,
            pack_vector(np.ones(4)),
            3,
            False,
        )
    )
    assert migrate_down_latest(store._conn) == 5
    assert migrate_down_latest(store._conn) == 4  # newest first: the outbox goes (derived queue)
    with pytest.raises(psycopg.errors.CheckViolation):
        migrate_down_latest(store._conn)  # records are authoritative: never deleted by a rollback
    n = store._conn.execute("SELECT count(*) AS n FROM record_embeddings").fetchone()
    assert n is not None and n["n"] == 1  # the failed rollback left the cache table in place too
    assert store.get(PUB, "doc_section:example/docs:docs/p1.md#a") is not None
    assert migrate_up(store._conn) == [4, 5]  # restore the shared test schema to fully migrated


def test_embedding_table_constraints_reject_corrupt_rows(store: RecordStore) -> None:
    store.apply(doc_draft(1))
    rec = store.get(PUB, "doc_section:example/docs:docs/p1.md#a")
    assert rec is not None
    base: dict[str, Any] = dict(record_id=rec.record_id, model_key="m@1", input_fingerprint="f" * 64,
                                record_version_seq=1, content_hash=rec.content_hash, dim=4,
                                vector=pack_vector(np.ones(4)), token_count=3, truncated=False)  # fmt: skip
    bad = [
        {**base, "vector": b"\x00" * 7},  # size does not equal dim * 4
        {**base, "dim": 0},
        {**base, "input_fingerprint": "short"},
    ]
    for row in bad:
        with pytest.raises(psycopg.errors.CheckViolation):
            store.save_embedding(EmbeddingRow(**row))
    # A row for a version the authority does not hold is not an error: it is simply not stored.
    assert store.save_embedding(EmbeddingRow(**{**base, "record_version_seq": 2})) is False
    assert store.save_embedding(EmbeddingRow(**{**base, "content_hash": "0" * 64})) is False
    assert store.embedding_coverage("m@1")["current"] == 0


# --------------------------------------------------------------------------- embedding cache
def test_projection_state_can_be_lowered_and_cleared_by_reconciliation(store: RecordStore) -> None:
    """Regression: the real stack exposed an untyped-parameter error in this statement."""
    store.apply(draft())
    rec = store.get(PUB, draft().source_id)
    assert rec is not None
    store.mark_indexed(rec.record_id, 1)
    store.set_projection(rec.record_id, None)  # the published index does not hold it
    again = store.get(PUB, draft().source_id)
    assert again is not None and again.indexed_version_seq is None and again.indexed_at is None
    store.set_projection(rec.record_id, 1)
    assert store.get(PUB, draft().source_id).indexed_version_seq == 1  # type: ignore[union-attr]
    assert [r.record_id for r in store.page_records(None, 10)] == [rec.record_id]
    assert store.page_records(rec.record_id, 10) == []  # keyset paging


def test_embed_pending_covers_active_records_and_skips_tombstones(store: RecordStore) -> None:
    for n in (1, 2, 3):
        store.apply(doc_draft(n, f"text number {n}"))
    store.tombstone(PUB, "doc_section:example/docs:docs/p3.md#a", T0 + timedelta(days=1))
    emb = FixtureEmbedder()
    summary = embed_pending(store, emb, batch_size=2)
    assert summary.embedded == 2 and summary.refreshed_metadata_only == 0
    assert summary.coverage == {"active": 2, "current": 2, "stale": 0, "missing": 0, "truncated": 0}
    rows = store.embeddings_for(
        FIXTURE_MODEL_KEY, [r.record_id for r in store.page_records(None, 10)]
    )
    assert len(rows) == 2 and all(r.dim == 384 and len(r.vector) == 384 * 4 for r in rows.values())
    assert embed_pending(store, emb).embedded == 0  # nothing to do the second time


def test_unchanged_text_is_never_re_embedded_but_changed_text_is(store: RecordStore) -> None:
    store.apply(doc_draft(1, "stable text", version="v1", ts=T0))
    calls: list[int] = []

    class Counting(FixtureEmbedder):
        def embed_passages(self, texts):  # type: ignore[no-untyped-def]
            calls.append(len(texts))
            return super().embed_passages(texts)

    emb = Counting()
    embed_pending(store, emb)
    assert calls == [1]
    # A new source version whose embedded text (title + content) is identical: only metadata moves.
    assert (
        store.apply(doc_draft(1, "stable text", version="v2", ts=T0 + timedelta(days=1))).outcome
        is ApplyOutcome.UPDATED
    )
    s = embed_pending(store, emb)
    assert s.embedded == 0 and s.refreshed_metadata_only == 1 and calls == [1]
    row = next(
        iter(
            store.embeddings_for(
                FIXTURE_MODEL_KEY, [store.page_records(None, 1)[0].record_id]
            ).values()
        )
    )
    assert row.record_version_seq == 2  # the cache row now tracks the current version
    # Changed text does need the model.
    store.apply(doc_draft(1, "completely different text", version="v3", ts=T0 + timedelta(days=2)))
    s = embed_pending(store, emb)
    assert s.embedded == 1 and calls == [1, 1]


def test_a_vector_is_only_current_for_the_exact_record_version(store: RecordStore) -> None:
    store.apply(doc_draft(1, "first"))
    embed_pending(store, FixtureEmbedder())
    store.apply(doc_draft(1, "second", version="v2", ts=T0 + timedelta(days=1)))
    cov = store.embedding_coverage(FIXTURE_MODEL_KEY)
    assert cov["active"] == 1 and cov["current"] == 0 and cov["stale"] == 1  # never silently reused
    cands = store.embedding_candidates(FIXTURE_MODEL_KEY, 10)
    assert len(cands) == 1 and cands[0][1] is not None  # offered for re-embedding, old row visible


def test_models_never_mix_vectors_across_model_keys(store: RecordStore) -> None:
    store.apply(doc_draft(1))
    embed_pending(store, FixtureEmbedder())
    assert store.embedding_coverage(FIXTURE_MODEL_KEY)["current"] == 1
    other = store.embedding_coverage("bge-small-en-v1.5@5c38ec7c405e+r1")
    assert other["current"] == 0 and other["missing"] == 1  # a different model starts empty


def test_invalid_embedder_output_is_rejected_and_nothing_is_stored(store: RecordStore) -> None:
    store.apply(doc_draft(1))

    class Nan(FixtureEmbedder):
        def embed_passages(self, texts):  # type: ignore[no-untyped-def]
            return [EmbeddedText(np.full(384, np.nan, dtype=np.float32), 1, False) for _ in texts]

    class WrongDim(FixtureEmbedder):
        def embed_passages(self, texts):  # type: ignore[no-untyped-def]
            return [
                EmbeddedText(np.ones(10, dtype=np.float32) / np.sqrt(10), 1, False) for _ in texts
            ]

    for bad in (Nan(), WrongDim()):
        with pytest.raises(EmbeddingError):
            embed_pending(store, bad)
    assert store.embedding_coverage(FIXTURE_MODEL_KEY)["current"] == 0


def test_truncated_inputs_are_recorded_not_hidden(store: RecordStore) -> None:
    store.apply(doc_draft(1))

    class Trunc(FixtureEmbedder):
        def embed_passages(self, texts):  # type: ignore[no-untyped-def]
            return [EmbeddedText(r.vector, 512, True) for r in super().embed_passages(texts)]

    s = embed_pending(store, Trunc())
    assert s.truncated_inputs == 1 and s.coverage["truncated"] == 1


def test_fingerprint_stored_matches_the_exact_embedded_text(store: RecordStore) -> None:
    store.apply(doc_draft(1, "alpha"))
    embed_pending(store, FixtureEmbedder())
    rec = store.page_records(None, 1)[0]
    row = store.embeddings_for(FIXTURE_MODEL_KEY, [rec.record_id])[rec.record_id]
    assert row.input_fingerprint == input_fingerprint(
        FIXTURE_MODEL_KEY, passage_text(rec.draft.title, rec.draft.content)
    )


# --------------------------------------------------------------------------- snapshot ingest
def test_snapshot_ingest_is_idempotent_ordered_and_never_deletes(
    store: RecordStore, tmp_path: Path
) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    src, cache = make_git_snapshot(
        tmp_path / "a", {"docs/guide.md": GOOD_PAGE, "docs/other.md": OTHER_PAGE}
    )
    first = ingest_git_docs(store, src, cache, download=False)
    assert first.documents == 2 and first.applied == {"inserted": first.sections}
    state = store.get_sync_state(PUB, src.source_key)
    assert state is not None and state.last_status == "ok"
    assert (
        state.checkpoint["commit"] == src.commit and state.checkpoint["scope"] == "pinned_snapshot"
    )
    again = ingest_git_docs(store, src, cache, download=False)
    assert again.applied == {"duplicate": first.sections}  # replay changes nothing
    assert store.counts()["conflicts"] == 0

    # A NEWER snapshot of the same repository: one page edited, one page gone.
    src2, cache2 = make_git_snapshot(
        tmp_path / "b",
        {"docs/guide.md": GOOD_PAGE + b" Edited later."},
        commit_date="2026-04-01T00:00:00+00:00",
    )
    second = ingest_git_docs(store, src2, cache2, download=False)
    assert second.applied.get("updated", 0) >= 1
    assert second.absent_from_snapshot > 0  # other.md sections are *reported*...
    other = [
        r
        for r in store.all_for_source(PUB, src.source_key)
        if r.draft.extra["path"] == "docs/other.md"
    ]
    assert other and not any(r.tombstoned for r in other)  # ...but never silently removed

    # Re-applying the OLDER snapshot is refused outright, and the data stays on the newer commit.
    with pytest.raises(GitDocsError, match="older snapshot"):
        ingest_git_docs(store, src, cache, download=False)
    guide = [
        r
        for r in store.all_for_source(PUB, src.source_key)
        if r.draft.extra["path"] == "docs/guide.md"
    ]
    assert all(r.draft.extra["commit"] == src2.commit for r in guide)


def test_dry_run_writes_nothing(store: RecordStore, tmp_path: Path) -> None:
    src, cache = make_git_snapshot(tmp_path, {"docs/guide.md": GOOD_PAGE})
    out = ingest_git_docs(None, src, cache, download=False)
    assert out.dry_run and out.sections > 0 and out.manifest["totals"]["documents"] == 1
    assert store.counts()["total"] == 0 and store.get_sync_state(PUB, src.source_key) is None


def test_max_records_is_a_hard_cap_even_inside_a_batch(store: RecordStore) -> None:
    for n in range(1, 6):
        store.apply(doc_draft(n, f"text {n}"))
    s = embed_pending(store, FixtureEmbedder(), batch_size=4, max_records=3)
    assert s.embedded == 3 and s.coverage["current"] == 3 and s.coverage["missing"] == 2
    assert embed_pending(store, FixtureEmbedder(), batch_size=4).embedded == 2
