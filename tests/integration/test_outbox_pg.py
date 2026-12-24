"""REAL PostgreSQL: the transactional outbox, leases, fencing, retries and sync serialisation.

Dedicated ``*_test`` database only. Records are SYNTHETIC.
"""

from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest

from contextforge.db.migrate import migrate_down_latest, migrate_up
from contextforge.db.store import (
    CheckpointConflict,
    RecordStore,
    SyncInProgress,
    connect,
)
from contextforge.domain import SourceType
from contextforge.ingest import _refuse_regression, ingest_github_issues
from contextforge.outbox import Outbox, OutboxConfig
from contextforge.sources import get_github_source
from tests.helpers import FakeGitHub, serve_feed, synthetic_issue
from tests.integration.test_phase2_pg import T0, doc_draft
from tests.unit.test_domain import draft

PUB = "public"
SRC = get_github_source("fastapi/fastapi")


def events(store: RecordStore, **where: Any) -> list[dict[str, Any]]:
    clause = " AND ".join(f"{k}=%s" for k in where) or "true"
    return store.conn.execute(
        f"SELECT * FROM index_outbox WHERE {clause} ORDER BY event_id",
        tuple(where.values()),
    ).fetchall()


def rid(store: RecordStore, n: int = 1) -> uuid.UUID:
    r = store.get(PUB, f"doc_section:example/docs:docs/p{n}.md#a")
    assert r is not None
    return r.record_id


def expire(store: RecordStore, event_id: int) -> None:
    store.conn.execute(
        "UPDATE index_outbox SET lease_expires_at = now() - interval '1 second' WHERE event_id=%s",
        (event_id,),
    )


def ob(store: RecordStore, owner: str = "w1", **cfg: Any) -> Outbox:
    return Outbox(store.conn, owner, OutboxConfig(**cfg))


def newer(n: int, version: int, text: str = "body") -> Any:
    return doc_draft(n, text, version=f"v{version}", ts=T0 + timedelta(days=version))


# --------------------------------------------------------------------------- migration 0004
def test_migration_0004_backfills_only_unprojected_rows_and_preserves_everything(
    store: RecordStore,
) -> None:
    for n in (1, 2, 3):
        store.apply(doc_draft(n))
    store.mark_indexed(rid(store, 1), 1)  # recorded as projected: must NOT be re-queued blindly
    store.save_sync_state(
        PUB,
        "k",
        SourceType.DOC_SECTION,
        status="ok",
        checkpoint={"x": 1},
        run={},
        error=None,
        success=True,
    )
    before = [(r.record_id, r.content_hash, r.version_seq) for r in store.page_records(None, 10)]
    assert migrate_down_latest(store.conn) == 5  # tenancy tables are synthetic demo state
    assert migrate_down_latest(store.conn) == 4  # the queue is derived: dropping it loses no record
    assert [
        (r.record_id, r.content_hash, r.version_seq) for r in store.page_records(None, 10)
    ] == before
    assert migrate_up(store.conn) == [4, 5]
    back = events(store)
    assert {e["record_id"] for e in back} == {rid(store, 2), rid(store, 3)}  # the unprojected two
    assert {(e["reason"], e["status"], e["event_type"]) for e in back} == {
        ("backfill", "pending", "upsert")
    }
    assert [
        (r.record_id, r.content_hash, r.version_seq) for r in store.page_records(None, 10)
    ] == before
    assert all(
        r.indexed_index is None for r in store.page_records(None, 10)
    )  # "unknown", not faked
    state = store.get_sync_state(PUB, "k")
    assert state is not None and state.checkpoint == {"x": 1} and state.revision == 0
    assert migrate_up(store.conn) == []  # idempotent
    store.conn.execute("DELETE FROM index_outbox")  # leave a clean slate for the next test


# --------------------------------------------------------------------------- emission
def test_accepted_changes_emit_exactly_one_event_each_in_the_same_transaction(
    store: RecordStore,
) -> None:
    store.apply(doc_draft(1))
    assert [
        (e["version_seq"], e["event_type"], e["reason"], e["status"]) for e in events(store)
    ] == [(1, "upsert", "change", "pending")]
    store.apply(doc_draft(1))  # duplicate
    store.apply(doc_draft(1, "other", version="v1"))  # same version, different content: conflict
    store.apply(doc_draft(1, "ancient", version="v0", ts=T0 - timedelta(days=9)))  # stale
    assert len(events(store)) == 1  # none of those is a new version
    store.apply(newer(1, 2, "changed"))
    store.tombstone(PUB, "doc_section:example/docs:docs/p1.md#a", T0 + timedelta(days=5))
    assert [(e["version_seq"], e["event_type"]) for e in events(store)] == [
        (1, "upsert"), (2, "upsert"), (3, "tombstone"),
    ]  # fmt: skip
    store.tombstone(
        PUB, "doc_section:example/docs:docs/p1.md#a", T0 + timedelta(days=5)
    )  # idempotent
    assert len(events(store)) == 3


def test_an_access_metadata_change_is_its_own_event_type(store: RecordStore) -> None:
    box = draft(corpus_id="sandbox", visibility="restricted", acl_principals=("user:alice",))
    store.apply(box)
    changed = box.model_copy(
        update={"acl_principals": ("user:alice", "user:bob"), "source_version": "v2",
                "source_updated_at": box.source_updated_at + timedelta(days=1)}  # type: ignore[operator]
    )  # fmt: skip
    store.apply(changed)
    assert [e["event_type"] for e in events(store)] == ["upsert", "access_change"]


def test_events_carry_identity_only_no_text_credentials_or_vectors(store: RecordStore) -> None:
    store.apply(doc_draft(1, "SECRET-BODY-MARKER"))
    row = events(store)[0]
    blob = json.dumps(row, default=str)
    assert "SECRET-BODY-MARKER" not in blob and "Page 1" not in blob
    cols = set(row)
    assert not cols & {"content", "title", "payload", "vector", "password", "token"}


def test_a_failed_transaction_leaves_neither_the_record_nor_its_event(
    store: RecordStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: Any, **k: Any) -> None:
        raise RuntimeError("outbox insert failed")

    monkeypatch.setattr(RecordStore, "_emit", boom)
    with pytest.raises(RuntimeError):
        store.apply(doc_draft(1))
    assert store.get(PUB, "doc_section:example/docs:docs/p1.md#a") is None  # insert rolled back
    assert events(store) == [] and store.counts()["total"] == 0
    monkeypatch.undo()
    store.apply(doc_draft(1))
    monkeypatch.setattr(RecordStore, "_emit", boom)
    with pytest.raises(RuntimeError):
        store.apply(newer(1, 2, "new"))
    rec = store.get(PUB, "doc_section:example/docs:docs/p1.md#a")
    assert (
        rec is not None and rec.version_seq == 1 and rec.draft.content == "body"
    )  # update rolled back
    hist = store.conn.execute("SELECT count(*) AS n FROM record_versions").fetchone()
    assert hist is not None and hist["n"] == 1  # and no history row either
    with pytest.raises(RuntimeError):
        store.tombstone(PUB, "doc_section:example/docs:docs/p1.md#a", T0 + timedelta(days=3))
    rec = store.get(PUB, "doc_section:example/docs:docs/p1.md#a")
    assert rec is not None and not rec.tombstoned and len(events(store)) == 1


# --------------------------------------------------------------------------- claiming
def test_concurrent_claimers_never_share_an_event_and_together_cover_all(
    pg_dsn: str, store: RecordStore
) -> None:
    for n in range(1, 241):
        store.apply(doc_draft(n))
    claimed: list[list[int]] = []
    lock = threading.Lock()

    def claimer(i: int) -> None:
        with connect(pg_dsn) as conn:
            o = Outbox(conn, f"c{i}", OutboxConfig(lease_seconds=120))
            mine: list[int] = []
            while batch := o.claim(7):
                mine += [lease.event_id for lease in batch]
            with lock:
                claimed.append(mine)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(claimer, range(8)))
    flat = [e for part in claimed for e in part]
    assert len(flat) == len(set(flat)) == 240  # no double claim, nothing lost
    assert sum(1 for part in claimed if part) > 1  # the work really was shared
    assert {e["status"] for e in events(store)} == {"leased"}
    assert len({e["lease_token"] for e in events(store)}) == 240  # a unique fencing token each


def test_claims_are_bounded_ordered_and_skip_records_that_are_being_worked(
    store: RecordStore,
) -> None:
    for n in (1, 2, 3):
        store.apply(doc_draft(n))
    store.apply(newer(1, 2))  # a second event for record 1
    o = ob(store)
    first = o.claim(1)
    assert [x.version_seq for x in first] == [1] and first[0].record_id == rid(store, 1)
    rest = o.claim(10)  # record 1's second event is held back while its first is leased
    assert {x.record_id for x in rest} == {rid(store, 2), rid(store, 3)}
    assert all(x.attempts == 1 for x in first + rest) and all(x.remaining_s > 50 for x in first)


def test_not_yet_due_events_are_not_claimed(store: RecordStore) -> None:
    store.apply(doc_draft(1))
    store.conn.execute("UPDATE index_outbox SET next_attempt_at = now() + interval '1 hour'")
    assert ob(store).claim(10) == []


# --------------------------------------------------------------------------- leases and fencing
def test_an_expired_owner_is_fenced_out_of_ack_retry_dead_and_bookkeeping(
    store: RecordStore,
) -> None:
    store.apply(doc_draft(1))
    old = ob(store, "old").claim(1)[0]
    expire(store, old.event_id)
    new = ob(store, "new").claim(1)[0]  # the next claimer takes over the expired lease
    assert new.event_id == old.event_id and new.token > old.token and new.attempts == 2
    me = ob(store, "old")
    assert me.ack(old, "done", 1, "idx") is False
    assert (
        me.retry(old, "x", 1.0) is False and me.dead(old, "r") is False and me.release(old) is False
    )
    rec = store.get(PUB, "doc_section:example/docs:docs/p1.md#a")
    assert rec is not None and rec.indexed_version_seq is None  # the stale owner changed nothing
    assert events(store)[0]["status"] == "leased" and events(store)[0]["lease_token"] == new.token
    assert ob(store, "new").ack(new, "done", 1, "idx") is True
    rec = store.get(PUB, "doc_section:example/docs:docs/p1.md#a")
    assert rec is not None and rec.indexed_version_seq == 1 and rec.indexed_index == "idx"


def test_an_expired_lease_cannot_be_acknowledged_even_if_nobody_took_it_over(
    store: RecordStore,
) -> None:
    store.apply(doc_draft(1))
    lease = ob(store).claim(1)[0]
    expire(store, lease.event_id)
    assert ob(store).ack(lease, "done", 1, "idx") is False  # database clock says it expired
    rec = store.get(PUB, "doc_section:example/docs:docs/p1.md#a")
    assert rec is not None and rec.indexed_version_seq is None
    assert ob(store, "other").claim(1)[0].event_id == lease.event_id  # work is not lost


def test_repeated_lease_expiry_ends_in_a_dead_letter_not_an_endless_loop(
    store: RecordStore,
) -> None:
    store.apply(doc_draft(1))
    o = ob(store, "w", max_attempts=2)
    for _ in range(2):
        lease = o.claim(1)[0]
        expire(store, lease.event_id)
    assert o.claim(1) == []  # exhausted: moved to the dead letters instead of being claimed
    e = events(store)[0]
    assert e["status"] == "dead" and e["terminal_reason"] == "lease_expired_attempts_exhausted"
    assert o.requeue_dead() == 1 and events(store)[0]["attempts"] == 0
    assert len(o.claim(1)) == 1


def test_crash_after_claim_recovers_when_the_lease_expires(store: RecordStore) -> None:
    for n in (1, 2):
        store.apply(doc_draft(n))
    ob(store, "crashed").claim(10)  # claimed, never acknowledged
    assert ob(store, "second").claim(10) == []  # leases still valid: nobody steals live work
    store.conn.execute("UPDATE index_outbox SET lease_expires_at = now() - interval '1 second'")
    got = ob(store, "second").claim(10)
    assert len(got) == 2 and all(x.attempts == 2 for x in got)


# --------------------------------------------------------------------------- retry / dead letter
def test_retry_schedules_a_later_attempt_and_records_a_short_error_code(store: RecordStore) -> None:
    store.apply(doc_draft(1))
    o = ob(store)
    lease = o.claim(1)[0]
    assert o.retry(lease, "BackendUnavailable", 3600.0) is True
    e = events(store)[0]
    assert e["status"] == "pending" and e["last_error_code"] == "BackendUnavailable"
    assert e["lease_token"] is None and e["attempts"] == 1
    assert o.claim(10) == []  # backing off
    store.conn.execute("UPDATE index_outbox SET next_attempt_at = now()")
    assert o.claim(10)[0].attempts == 2


def test_dead_letters_are_durable_and_requeue_is_explicit_bounded_and_filterable(
    store: RecordStore,
) -> None:
    for n in (1, 2, 3):
        store.apply(doc_draft(n))
    o = ob(store)
    a, b, c = o.claim(3)
    assert o.dead(a, "index_conflict_requires_repair", "x") and o.dead(b, "record_missing")
    assert o.ack(c, "done", 1, "idx")
    assert o.claim(10) == []  # dead letters never come back by themselves
    assert o.requeue_dead(10, "no_such_reason") == 0
    assert o.requeue_dead(1, "record_missing") == 1
    assert {e["status"] for e in events(store)} == {"pending", "dead", "done"}
    assert o.requeue_dead(10) == 1 and not events(store, status="dead")


def test_acking_one_event_coalesces_older_pending_events_of_the_same_record(
    store: RecordStore,
) -> None:
    store.apply(doc_draft(1))
    store.apply(newer(1, 2, "two"))
    store.apply(newer(1, 3, "three"))
    store.apply(doc_draft(2))
    o = ob(store)
    first = o.claim(1)[0]  # the version-1 event
    assert first.version_seq == 1
    # The worker projected the CURRENT version (3), so the claimed v1 event is superseded and the
    # other pending events up to v3 are covered; the other record is untouched.
    assert o.ack(first, "superseded", 3, "idx", reason="superseded by projected version 3")
    by = {(e["record_id"], e["version_seq"]): e["status"] for e in events(store)}
    assert (
        by[(rid(store, 1), 1)]
        == by[(rid(store, 2 - 1), 2)]
        == by[(rid(store, 1), 3)]
        == "superseded"
    )
    assert by[(rid(store, 2), 1)] == "pending"
    rec = store.get(PUB, "doc_section:example/docs:docs/p1.md#a")
    assert rec is not None and rec.indexed_version_seq == 3 and rec.indexed_index == "idx"
    assert all(e["terminal_reason"] for e in events(store, status="superseded"))


def test_bookkeeping_only_moves_forward_on_ack_and_reconciliation_uses_compare_and_set(
    store: RecordStore,
) -> None:
    store.apply(doc_draft(1))
    store.apply(newer(1, 2))
    r = rid(store)
    store.mark_indexed(r, 2, "idx2")
    store.mark_indexed(r, 1, "idx1")  # a late, older projection cannot lower or relabel
    rec = store.get_by_id(r)
    assert rec is not None and (rec.indexed_version_seq, rec.indexed_index) == (2, "idx2")
    assert store.set_projection(r, 1, "idxR", expect=1) is False  # observed 1, actually 2: refused
    assert store.get_by_id(r).indexed_version_seq == 2  # type: ignore[union-attr]
    assert store.set_projection(r, None, expect=2) is True  # an informed lowering is allowed
    rec = store.get_by_id(r)
    assert rec is not None and rec.indexed_version_seq is None and rec.indexed_index is None


# --------------------------------------------------------------------------- enqueue / prune / stats
def test_enqueue_is_idempotent_and_rearms_only_finished_events(store: RecordStore) -> None:
    store.apply(doc_draft(1))
    o = ob(store)
    r = rid(store)
    assert o.enqueue(r, PUB, 1, "reconcile", "upsert") is True  # new identity
    assert o.enqueue(r, PUB, 1, "reconcile", "upsert") is False  # live: left alone
    lease = o.claim(5)
    assert len(lease) == 2 and o.enqueue(r, PUB, 1, "reconcile", "upsert") is False  # leased: alone
    done = next(x for x in lease if x.reason == "reconcile")
    assert o.ack(done, "done", 1, "idx")
    assert o.enqueue(r, PUB, 1, "reconcile", "upsert") is True  # finished: re-armed for repair
    assert (
        events(store, reason="reconcile")[0]["status"] == "pending"
        and events(store, reason="reconcile")[0]["attempts"] == 0
    )
    with pytest.raises(ValueError):
        o.enqueue(r, PUB, 1, "weird", "upsert")


def test_prune_removes_only_old_finished_events_never_open_or_dead_ones(store: RecordStore) -> None:
    for n in range(1, 6):
        store.apply(doc_draft(n))
    o = ob(store)
    leases = o.claim(5)
    o.ack(leases[0], "done", 1, "i")
    o.ack(leases[1], "superseded", 1, "i", reason="x")
    o.dead(leases[2], "r")
    o.retry(leases[3], "e", 0.0)  # pending again; leases[4] stays leased
    assert o.prune(1.0) == 0  # nothing is old enough
    store.conn.execute(
        "UPDATE index_outbox SET completed_at = now() - interval '3 days' WHERE completed_at IS NOT NULL"
    )
    assert o.prune(1.0, limit=1) == 1  # bounded
    assert o.prune(1.0) == 1
    assert {e["status"] for e in events(store)} == {"dead", "pending", "leased"}  # all kept


def test_stats_are_bounded_aggregates_without_record_ids_or_content(store: RecordStore) -> None:
    for n in range(1, 6):
        store.apply(doc_draft(n, f"text-{n}"))
    o = ob(store)
    ls = o.claim(4)
    o.ack(ls[0], "done", 1, "i")
    o.retry(ls[1], "BackendUnavailable", 0.0)
    o.dead(ls[2], "index_conflict_requires_repair")
    expire(store, ls[3].event_id)
    store.conn.execute(
        "UPDATE index_outbox SET created_at = now() - interval '90 seconds' WHERE status='pending'"
    )
    s = o.stats()
    assert s["queue"] == {"pending": 2, "leased": 1, "done": 1, "superseded": 0, "dead": 1}
    assert s["expired_leases"] == 1 and s["dead_letters_by_reason"] == {
        "index_conflict_requires_repair": 1
    }
    assert 85 < s["oldest_pending_age_s"] < 200 and s["open_events_with_errors"] == 1
    assert s["completed_last_hour"] == 1 and s["enqueue_to_ack_lag_s_last_hour"]["p50"] is not None
    assert s["projection"] == {"records": 5, "projected_current": 1, "not_projected": 4}
    blob = json.dumps(s, default=str)
    assert str(rid(store, 1)) not in blob and "text-1" not in blob  # no IDs, no content
    assert len(blob) < 1500  # bounded size regardless of queue length


# --------------------------------------------------------------------------- sync serialisation
def test_a_source_can_only_be_synced_by_one_process_at_a_time(
    pg_dsn: str, store: RecordStore
) -> None:
    with store.source_lock(PUB, "github:fastapi/fastapi"), connect(pg_dsn) as other:
        with (
            pytest.raises(SyncInProgress),
            RecordStore(other).source_lock(PUB, "github:fastapi/fastapi"),
        ):
            pass
        with RecordStore(other).source_lock(PUB, "github:other/repo"):  # a different source
            pass
    with connect(pg_dsn) as other, RecordStore(other).source_lock(PUB, "github:fastapi/fastapi"):
        pass  # released: now it is free


def test_checkpoint_saves_are_compare_and_swap_so_a_stale_run_cannot_regress_one(
    store: RecordStore,
) -> None:
    key = "github:fastapi/fastapi"

    def save(cp: dict[str, Any], expected: int | None) -> None:
        store.save_sync_state(
            PUB,
            key,
            SourceType.GITHUB_ISSUE,
            status="ok",
            checkpoint=cp,
            run={},
            error=None,
            success=True,
            expected_revision=expected,
        )

    save({"since": "2026-01-02T00:00:00Z"}, None)  # first writer: no row existed
    with pytest.raises(CheckpointConflict):
        save({"since": "2026-01-01T00:00:00Z"}, None)  # a second "first writer" loses
    st = store.get_sync_state(PUB, key)
    assert st is not None and st.revision == 1
    save({"since": "2026-01-03T00:00:00Z"}, 1)  # run A (read revision 1) wins
    with pytest.raises(CheckpointConflict):
        save({"since": "2026-01-02T12:00:00Z"}, 1)  # run B also read revision 1: refused
    st = store.get_sync_state(PUB, key)
    assert (
        st is not None and st.revision == 2 and st.checkpoint == {"since": "2026-01-03T00:00:00Z"}
    )
    with pytest.raises(CheckpointConflict):
        _refuse_regression({"since": "2026-01-03T00:00:00Z"}, {"since": "2026-01-02T00:00:00Z"})
    _refuse_regression(
        {"since": "2026-01-03T00:00:00Z"}, {"since": "2026-01-03T00:00:00Z"}
    )  # equal is fine


def test_concurrent_syncs_of_one_source_are_serialised_and_the_loser_changes_nothing(
    pg_dsn: str, store: RecordStore
) -> None:
    from tests.integration.test_ingest_pg import cfg

    gh = FakeGitHub()
    serve_feed(gh, [synthetic_issue(1, "2026-03-01T00:00:00Z")], per_page=100)
    inside, release = threading.Event(), threading.Event()
    inner = gh.responder

    def slow(request: Any) -> Any:
        if request.url.path.endswith("/issues"):
            inside.set()
            assert release.wait(20)
        return inner(request) if inner else None

    gh.responder = slow
    out: dict[str, Any] = {}

    def first() -> None:
        with connect(pg_dsn) as conn:
            out["first"] = ingest_github_issues(
                cfg(pg_dsn), RecordStore(conn), SRC, transport=gh.transport()
            )

    t = threading.Thread(target=first)
    t.start()
    assert inside.wait(20)
    with pytest.raises(
        SyncInProgress
    ):  # the second run is refused while the first holds the source
        ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh.transport())
    assert store.get_sync_state(PUB, SRC.source_key) is None  # it wrote nothing at all
    release.set()
    t.join(30)
    assert out["first"].status == "ok"
    st = store.get_sync_state(PUB, SRC.source_key)
    assert st is not None and st.revision == 1 and st.checkpoint["since"] == "2026-03-01T00:00:00Z"
    again = ingest_github_issues(
        cfg(pg_dsn), store, SRC, transport=gh.transport()
    )  # serial run is fine
    assert again.status == "ok"
