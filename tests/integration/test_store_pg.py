"""Authority store against REAL PostgreSQL: ordering, tombstones, concurrency, migrations."""

from __future__ import annotations

import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from contextforge.db.migrate import (
    MigrationError,
    applied_versions,
    migrate_down_latest,
    migrate_up,
)
from contextforge.db.store import ApplyOutcome, RecordStore, connect
from tests.unit.test_domain import draft

PUB = "public"
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def version(n: int, content: str | None = None):
    ts = T0 + timedelta(hours=n)
    return draft(
        content=content or f"content v{n}",
        source_updated_at=ts,
        source_version=ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def test_insert_then_duplicate_then_update(store: RecordStore) -> None:
    a = store.apply(version(1))
    assert (a.outcome, a.version_seq) == (ApplyOutcome.INSERTED, 1)
    assert store.apply(version(1)).outcome is ApplyOutcome.DUPLICATE
    b = store.apply(version(2))
    assert (b.outcome, b.version_seq) == (ApplyOutcome.UPDATED, 2)
    rec = store.get(PUB, version(1).source_id)
    assert rec is not None and rec.draft.content == "content v2" and rec.version_seq == 2


def test_older_event_cannot_overwrite_newer_state(store: RecordStore) -> None:
    store.apply(version(5))
    assert store.apply(version(2)).outcome is ApplyOutcome.STALE
    rec = store.get(PUB, version(5).source_id)
    assert rec is not None and rec.draft.content == "content v5" and rec.version_seq == 1


def test_same_version_different_content_is_recorded_as_conflict_i5(store: RecordStore) -> None:
    store.apply(version(3))
    res = store.apply(version(3, content="tampered"))
    assert res.outcome is ApplyOutcome.CONFLICT
    assert store.counts()["conflicts"] == 1
    rec = store.get(PUB, version(3).source_id)
    assert rec is not None and rec.draft.content == "content v3"  # not silently replaced


def test_tombstone_then_replayed_old_upsert_cannot_resurrect_i4(store: RecordStore) -> None:
    d = version(1)
    store.apply(d)
    t = store.tombstone(PUB, d.source_id, T0 + timedelta(hours=10))
    assert t.outcome is ApplyOutcome.TOMBSTONED and t.version_seq == 2
    assert store.apply(version(1)).outcome is ApplyOutcome.STALE
    assert store.apply(version(2)).outcome is ApplyOutcome.STALE
    rec = store.get(PUB, d.source_id)
    assert rec is not None and rec.tombstoned and rec.draft.content == "" and rec.draft.title == ""


def test_genuinely_newer_version_after_tombstone_is_a_new_version(store: RecordStore) -> None:
    d = version(1)
    store.apply(d)
    store.tombstone(PUB, d.source_id, T0 + timedelta(hours=2))
    res = store.apply(version(9))
    assert res.outcome is ApplyOutcome.UPDATED and res.version_seq == 3
    rec = store.get(PUB, d.source_id)
    assert rec is not None and not rec.tombstoned


def test_tombstone_is_idempotent_and_ignores_older_observations(store: RecordStore) -> None:
    d = version(4)
    store.apply(d)
    first = store.tombstone(PUB, d.source_id, T0 + timedelta(hours=10))
    assert (
        store.tombstone(PUB, d.source_id, T0 + timedelta(hours=10)).outcome
        is ApplyOutcome.DUPLICATE
    )
    assert (
        store.tombstone(PUB, d.source_id, T0 + timedelta(hours=9)).outcome is ApplyOutcome.DUPLICATE
    )
    rec = store.get(PUB, d.source_id)
    assert rec is not None and rec.version_seq == first.version_seq
    with pytest.raises(KeyError):
        store.tombstone(PUB, "github_issue:fastapi/fastapi#404", T0)
    with pytest.raises(ValueError):
        store.tombstone(PUB, d.source_id, datetime(2026, 1, 1))


def test_history_is_hash_only_and_contiguous(store: RecordStore) -> None:
    for n in (1, 2, 3):
        store.apply(version(n))
    rows = store._conn.execute(
        "SELECT version_seq, content_hash FROM record_versions ORDER BY version_seq"
    ).fetchall()
    assert [r["version_seq"] for r in rows] == [1, 2, 3]
    cols = {r["column_name"] for r in store._conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='record_versions'"
    )}  # fmt: skip
    assert "content" not in cols


def test_public_corpus_refuses_restricted_records_at_model_and_database_level(
    store: RecordStore,
) -> None:
    from pydantic import ValidationError

    from contextforge.domain import Visibility

    with pytest.raises(ValidationError):  # first line of defence: the model itself
        draft(corpus_id="public", visibility=Visibility.RESTRICTED)
    # second line: the CHECK constraint still refuses a row written around the model
    # (see test_database_enforces_corpus_scoped_uniqueness_and_shape for the raw-SQL probe).
    assert store.counts()["total"] == 0


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    versions=st.lists(st.integers(min_value=1, max_value=8), min_size=1, max_size=25),
    tombstone_at=st.one_of(st.none(), st.integers(min_value=1, max_value=12)),
)
def test_any_order_with_duplicates_converges_to_latest_state_i5(
    store: RecordStore, versions: list[int], tombstone_at: int | None
) -> None:
    store._conn.execute("TRUNCATE records, record_versions, record_conflicts CASCADE")
    sid = version(1).source_id
    events: list[tuple[str, int]] = [("up", v) for v in versions]
    if tombstone_at is not None:
        events.append(("tomb", tombstone_at))
        store.apply(version(1))  # a tombstone needs an existing record
    for kind, n in events:
        if kind == "up":
            store.apply(version(n))
        else:
            store.tombstone(PUB, sid, T0 + timedelta(hours=n))
    rec = store.get(PUB, sid)
    assert rec is not None
    # Expected winner: the event with the largest timestamp; at a tie a tombstone wins.
    candidates = [(n, 0) for k, n in events if k == "up"] + [
        (n, 1) for k, n in events if k == "tomb"
    ]
    if tombstone_at is not None:
        candidates.append((1, 0))
    top = max(candidates)
    assert rec.tombstoned == (top[1] == 1)
    assert rec.draft.source_updated_at == T0 + timedelta(hours=top[0])
    if not rec.tombstoned:
        assert rec.draft.content == f"content v{top[0]}"
    seqs = [
        r["version_seq"]
        for r in store._conn.execute("SELECT version_seq FROM record_versions ORDER BY version_seq")
    ]
    assert seqs == list(range(1, len(seqs) + 1)) and rec.version_seq == len(seqs)


def test_concurrent_writers_converge_and_history_stays_monotonic(
    pg_dsn: str, store: RecordStore
) -> None:
    order = list(range(1, 13)) * 2
    random.Random(7).shuffle(order)

    def work(n: int) -> ApplyOutcome:
        with RecordStore.open(pg_dsn) as s:
            return s.apply(version(n)).outcome

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = Counter(pool.map(work, order))
    rec = store.get(PUB, version(1).source_id)
    assert rec is not None and rec.draft.content == "content v12"
    rows = store._conn.execute(
        "SELECT version_seq, source_updated_at FROM record_versions ORDER BY version_seq"
    ).fetchall()
    assert [r["version_seq"] for r in rows] == list(range(1, len(rows) + 1))
    stamps = [r["source_updated_at"] for r in rows]
    assert stamps == sorted(stamps)  # accepted versions are applied in source order
    assert outcomes[ApplyOutcome.INSERTED] == 1
    assert store.counts()["conflicts"] == 0


def test_projection_tracking(store: RecordStore) -> None:
    store.apply(version(1))
    pending = store.pending_projection(10)
    assert [p.version_seq for p in pending] == [1]
    store.mark_indexed(pending[0].record_id, 1)
    assert store.pending_projection(10) == []
    store.apply(version(2))
    assert [p.version_seq for p in store.pending_projection(10)] == [2]
    store.mark_indexed(pending[0].record_id, 1)  # older ack must not regress the marker
    assert store.counts()["pending_projection"] == 1


def test_sync_state_roundtrip_and_last_success_only_moves_on_success(store: RecordStore) -> None:
    from contextforge.domain import SourceType

    key = "github:fastapi/fastapi"
    store.save_sync_state(PUB, key, SourceType.GITHUB_ISSUE, status="ok", checkpoint={"since": "x"},
                          run={"n": 1}, error=None, success=True)  # fmt: skip
    ok = store.get_sync_state(PUB, key)
    assert ok is not None and ok.last_success_at is not None and ok.checkpoint == {"since": "x"}
    store.save_sync_state(
        PUB,
        key,
        SourceType.GITHUB_ISSUE,
        status="rate_limited",
        checkpoint={"since": "x"},
        run={},
        error="limit",
        success=False,
    )
    limited = store.get_sync_state(PUB, key)
    assert limited is not None and limited.last_status == "rate_limited"
    assert limited.last_success_at == ok.last_success_at and limited.last_error == "limit"


def test_migrations_roll_back_and_forward_and_detect_tampering(pg_dsn: str) -> None:
    from contextforge.db.migrate import load_migrations

    migrations = load_migrations()
    assert [m.version for m in migrations] == [1, 2, 3, 4, 5]
    with connect(pg_dsn) as conn:
        assert migrate_up(conn) == []  # already applied by the session fixture
        assert migrate_down_latest(conn) == 5  # drops only synthetic tenancy/session tables
        assert migrate_down_latest(conn) == 4  # drops only the derived outbox + bookkeeping columns
        assert migrate_down_latest(conn) == 3  # drops only the derived embedding cache
        tables = {
            r["table_name"]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
            )
        }
        assert "record_embeddings" not in tables and "records" in tables
        assert migrate_down_latest(conn) == 2
        cols = {
            r["column_name"]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name='records'"
            )
        }
        assert "license_spdx" in cols and "acl_principals" not in cols  # v1 shape restored
        assert migrate_down_latest(conn) == 1
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
        )
        assert "records" not in {r["table_name"] for r in rows}
        assert migrate_up(conn) == [1, 2, 3, 4, 5]
        for version_no in (1, 2, 3, 4, 5):
            conn.execute(
                "UPDATE schema_migrations SET checksum='tampered' WHERE version=%s", (version_no,)
            )
            with pytest.raises(MigrationError, match="modified"):
                migrate_up(conn)
            conn.execute(
                "UPDATE schema_migrations SET checksum=%s WHERE version=%s",
                (migrations[version_no - 1].checksum, version_no),
            )
        assert applied_versions(conn).keys() == {1, 2, 3, 4, 5}


# Pinned v1 values (recorded before migration 0002, see tests/unit/test_domain.py).
V1_RECORD_ID = "a8b45fb0-5131-5f70-a25c-4ab4877fb842"
V1_HASH = "5f8065684c1d8797e950b997f9b157a1e3fdff12d49ccec5850d3d571e0f8e23"


def test_migration_0002_preserves_existing_v1_data_ids_hashes_and_checkpoints(
    pg_dsn: str,
) -> None:
    """Apply 0002 on top of a populated v1 database: nothing is lost, rewritten or re-keyed."""
    with connect(pg_dsn) as conn:
        conn.execute("TRUNCATE records, record_versions, record_conflicts, sync_state CASCADE")
        assert migrate_down_latest(conn) == 5
        assert migrate_down_latest(conn) == 4
        assert migrate_down_latest(conn) == 3
        assert migrate_down_latest(conn) == 2  # back to the v1 shape (0001 untouched)
        conn.execute(
            "INSERT INTO records (record_id, source_id, source_key, source_type, source_url,"
            " title, content, content_hash, source_updated_at, source_version, version_seq,"
            " corpus_id, visibility, access_model, license_spdx, license_url, attribution,"
            " extra, schema_version, indexed_version_seq, indexed_at)"
            " VALUES (%s, 'github_issue:fastapi/fastapi#1', 'github:fastapi/fastapi',"
            " 'github_issue', 'https://github.com/fastapi/fastapi/issues/1', 't', 'c', %s,"
            " '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 1, 'public', 'public', 'public',"
            " 'MIT', 'https://example.test/LICENSE', 'a', '{}', 1, 1, now())",
            (V1_RECORD_ID, V1_HASH),
        )
        conn.execute(
            "INSERT INTO record_versions (record_id, version_seq, source_version, content_hash)"
            " VALUES (%s, 1, '2026-01-01T00:00:00Z', %s)",
            (V1_RECORD_ID, V1_HASH),
        )
        conn.execute(
            "INSERT INTO sync_state (source_key, source_type, checkpoint, last_status)"
            " VALUES ('github:fastapi/fastapi', 'github_issue', %s, 'ok')",
            (psycopg.types.json.Jsonb({"since": "2026-01-01T00:00:00Z"}),),
        )
        assert migrate_up(conn) == [2, 3, 4, 5]  # the whole upgrade path, 0001 -> 0005

        store = RecordStore(conn)
        rec = store.get(PUB, "github_issue:fastapi/fastapi#1")
        assert rec is not None
        assert str(rec.record_id) == V1_RECORD_ID  # public-corpus IDs are unchanged
        assert rec.content_hash == V1_HASH and rec.version_seq == 1
        assert rec.draft.repository_license_spdx == "MIT"  # column renamed, value kept
        assert rec.draft.acl_principals == () and rec.draft.corpus_id == "public"
        assert rec.draft.record_id == rec.record_id  # derivation still reproduces the stored ID
        assert rec.draft.content_hash() == V1_HASH  # ... and the stored hash
        # The same source record re-applied after migration is a DUPLICATE, not a conflict.
        assert store.apply(draft()).outcome is ApplyOutcome.DUPLICATE
        assert store.counts()["conflicts"] == 0
        # Projection state predating the new index mapping is reset: re-project into v2.
        assert [r.version_seq for r in store.pending_projection(10)] == [1]
        state = store.get_sync_state(PUB, "github:fastapi/fastapi")
        assert state is not None and state.checkpoint == {"since": "2026-01-01T00:00:00Z"}
        hist = conn.execute("SELECT count(*) AS n FROM record_versions").fetchone()
        assert hist is not None and hist["n"] == 1


def test_migration_0002_down_refuses_to_collapse_two_corpora(
    pg_dsn: str, store: RecordStore
) -> None:
    sid = "github_issue:fastapi/fastapi#1"
    store.apply(draft())
    assert migrate_down_latest(store._conn) == 5  # public-only data: 0005 reverts cleanly
    assert migrate_down_latest(store._conn) == 4  # the newest migrations revert cleanly
    assert migrate_down_latest(store._conn) == 3
    # A second corpus holding the same source_id (representable since 0002, with the Phase 1-4
    # placeholder access model); inserted by hand because 0005 now forbids this combination.
    store._conn.execute(
        "INSERT INTO records (record_id, source_id, source_key, source_type, source_url, title,"
        " content, content_hash, source_updated_at, source_version, version_seq, corpus_id,"
        " visibility, access_model, repository_license_spdx, repository_license_url, attribution,"
        " extra, schema_version, acl_principals)"
        " SELECT gen_random_uuid(), source_id, source_key, source_type, source_url, title, content,"
        " content_hash, source_updated_at, source_version, version_seq, 'sandbox', 'restricted',"
        " access_model, repository_license_spdx, repository_license_url, attribution, extra,"
        " schema_version, acl_principals FROM records"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        migrate_down_latest(store._conn)  # cannot be represented under UNIQUE(source_id)
    # the failed rollback was atomic: schema and data are intact
    assert applied_versions(store._conn).keys() == {1, 2}
    n = store._conn.execute(
        "SELECT count(*) AS n FROM records WHERE source_id=%s", (sid,)
    ).fetchone()
    assert n is not None and n["n"] == 2  # both corpora's rows survived the refused rollback
    with pytest.raises(psycopg.errors.CheckViolation, match="migration 0005 refused"):
        migrate_up(store._conn)  # 0003 and 0004 apply, then 0005 refuses the legacy row...
    store._conn.execute("DELETE FROM records WHERE corpus_id='sandbox'")
    assert migrate_up(store._conn)[-1] == 5  # ...and goes through once it is resolved
    assert applied_versions(store._conn).keys() == {1, 2, 3, 4, 5}
    store._conn.execute("TRUNCATE records, record_versions, record_conflicts CASCADE")


SID = "github_issue:fastapi/fastapi#1"


def sandbox(**over: object):
    return draft(corpus_id="sandbox", visibility="restricted", **over)


def test_same_source_id_in_two_corpora_is_two_independent_records(store: RecordStore) -> None:
    pub, box = draft(content="public text"), sandbox(content="sandbox text")
    assert pub.record_id != box.record_id
    assert store.apply(pub).outcome is ApplyOutcome.INSERTED
    assert store.apply(box).outcome is ApplyOutcome.INSERTED  # no collision on source_id
    got_pub, got_box = store.get(PUB, SID), store.get("sandbox", SID)
    assert got_pub is not None and got_box is not None
    assert (got_pub.draft.content, got_box.draft.content) == ("public text", "sandbox text")
    assert got_pub.record_id != got_box.record_id
    assert got_box.draft.visibility.value == "restricted"
    assert store.get("other", SID) is None


def test_writes_in_one_corpus_never_touch_another(store: RecordStore) -> None:
    store.apply(draft(content="public v1"))
    store.apply(sandbox(content="sandbox v1"))
    # A newer version in the sandbox updates only the sandbox row ...
    newer = sandbox(
        content="sandbox v2",
        source_updated_at=T0 + timedelta(hours=1),
        source_version="2026-01-01T01:00:00Z",
    )
    assert store.apply(newer).outcome is ApplyOutcome.UPDATED
    pub = store.get(PUB, SID)
    assert pub is not None and pub.draft.content == "public v1" and pub.version_seq == 1
    # ... a tombstone in the sandbox does not tombstone the public record ...
    store.tombstone("sandbox", SID, T0 + timedelta(hours=5))
    pub = store.get(PUB, SID)
    assert pub is not None and not pub.tombstoned and pub.draft.content == "public v1"
    box = store.get("sandbox", SID)
    assert box is not None and box.tombstoned
    # ... and tombstoning the public record leaves the sandbox row alone (and vice versa).
    store.apply(sandbox(content="sandbox v3", source_updated_at=T0 + timedelta(hours=9),
                        source_version="2026-01-01T09:00:00Z"))  # fmt: skip
    store.tombstone(PUB, SID, T0 + timedelta(hours=6))
    box = store.get("sandbox", SID)
    assert box is not None and not box.tombstoned and box.draft.content == "sandbox v3"
    with pytest.raises(KeyError):
        store.tombstone("other", SID, T0)  # no such record in that corpus


def test_same_version_different_content_conflicts_only_within_a_corpus(store: RecordStore) -> None:
    store.apply(draft(content="public"))
    # Identical source_version but different payload in ANOTHER corpus is not a conflict ...
    assert store.apply(sandbox(content="sandbox")).outcome is ApplyOutcome.INSERTED
    assert store.counts()["conflicts"] == 0
    # ... while within one corpus it still is.
    assert store.apply(sandbox(content="changed")).outcome is ApplyOutcome.CONFLICT
    assert store.counts()["conflicts"] == 1


def test_database_enforces_corpus_scoped_uniqueness_and_shape(store: RecordStore) -> None:
    store.apply(draft())
    row = store._conn.execute("SELECT * FROM records").fetchone()
    assert row is not None

    def clone(**over: object) -> None:
        cols = {k: v for k, v in row.items() if k not in {"ingested_at", "updated_locally_at"}}
        cols.update(over)
        for k in ("extra",):
            cols[k] = psycopg.types.json.Jsonb(cols[k])
        names = ", ".join(cols)
        marks = ", ".join(["%s"] * len(cols))
        store._conn.execute(f"INSERT INTO records ({names}) VALUES ({marks})", list(cols.values()))

    uid = __import__("uuid").uuid4
    with pytest.raises(psycopg.errors.UniqueViolation):  # same (corpus, source_id)
        clone(record_id=uid())
    clone(  # other corpus: fine
        record_id=uid(), corpus_id="sandbox", visibility="restricted", access_model="acl"
    )
    with pytest.raises(psycopg.errors.CheckViolation):  # malformed corpus id
        clone(record_id=uid(), corpus_id="Bad Corpus", visibility="restricted", access_model="acl")
    with pytest.raises(psycopg.errors.CheckViolation):  # public corpus with a restricted record
        clone(
            record_id=uid(), source_id="github_issue:x/y#1", visibility="restricted",
            access_model="acl",
        )  # fmt: skip
    with pytest.raises(psycopg.errors.CheckViolation):  # public record carrying an ACL
        clone(record_id=uid(), source_id="github_issue:x/y#2", acl_principals=["user:alice"])


def test_acl_principals_round_trip_and_changes_are_not_silently_applied(
    store: RecordStore,
) -> None:
    a = sandbox(acl_principals=["group:eng", "user:alice"])
    assert store.apply(a).outcome is ApplyOutcome.INSERTED
    rec = store.get("sandbox", SID)
    assert rec is not None and rec.draft.acl_principals == ("group:eng", "user:alice")
    assert rec.draft.visibility.value == "restricted"
    # Same version, different ACL: the hash differs, so it is surfaced as a conflict (I5).
    widened = sandbox(acl_principals=["group:eng", "user:alice", "user:mallory"])
    assert store.apply(widened).outcome is ApplyOutcome.CONFLICT
    rec = store.get("sandbox", SID)
    assert rec is not None and rec.draft.acl_principals == ("group:eng", "user:alice")
    # A genuinely newer version may change the ACL.
    newer = sandbox(
        acl_principals=["user:alice"],
        source_updated_at=T0 + timedelta(hours=1),
        source_version="2026-01-01T01:00:00Z",
    )
    assert store.apply(newer).outcome is ApplyOutcome.UPDATED
    rec = store.get("sandbox", SID)
    assert rec is not None and rec.draft.acl_principals == ("user:alice",)


def test_sync_state_is_scoped_by_corpus(store: RecordStore) -> None:
    from contextforge.domain import SourceType

    key = "github:fastapi/fastapi"
    for corpus, since in (("public", "2026-01-01T00:00:00Z"), ("sandbox", "2030-01-01T00:00:00Z")):
        store.save_sync_state(
            corpus,
            key,
            SourceType.GITHUB_ISSUE,
            status="ok",
            checkpoint={"since": since},
            run={},
            error=None,
            success=True,
        )
    pub, box = store.get_sync_state("public", key), store.get_sync_state("sandbox", key)
    assert pub is not None and box is not None
    assert pub.checkpoint["since"] != box.checkpoint["since"]
    assert store.get_sync_state("other", key) is None
    assert [s.corpus_id for s in store.list_sync_states()] == ["public", "sandbox"]
