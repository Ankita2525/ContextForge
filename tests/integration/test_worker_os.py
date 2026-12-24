"""REAL PostgreSQL + REAL OpenSearch: the durable indexing worker and its failure modes.

Disposable ``cf-test-*`` indexes and the ``*_test`` database only. Documents are SYNTHETIC and
vectors come from the labelled FIXTURE embedder. Crashes are simulated with ``SimulatedCrash`` (a
BaseException raised from fault hooks), which leaves leases exactly as a dead process would.
"""

from __future__ import annotations

import contextlib
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from opensearchpy import OpenSearch

from contextforge.db.store import EmbeddingRow, RecordStore
from contextforge.ingest import project_pending
from contextforge.outbox import Outbox, OutboxConfig
from contextforge.reconcile import reconcile
from contextforge.retrieval.embeddings import (
    ModelUnavailable,
    input_fingerprint,
    pack_vector,
    passage_text,
)
from contextforge.retrieval.pipeline import embed_pending
from contextforge.retrieval.service import EmbedderProvider
from contextforge.search import lifecycle
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.worker import IndexingWorker, SimulatedCrash, WorkerConfig
from tests.fakes import FIXTURE_MODEL_KEY, FixtureEmbedder
from tests.integration.rig import FAST, PATIENT, PUB, SID, Rig
from tests.integration.test_outbox_pg import events, newer, rid
from tests.integration.test_phase2_pg import T0, doc_draft


def crash() -> None:
    raise SimulatedCrash


# =============================================================================== happy path
def test_worker_projects_every_change_kind_and_the_index_equals_the_authority(rig: Rig) -> None:
    s = rig.store
    for n in (1, 2, 3):
        s.apply(doc_draft(n, f"alpha{n} common"))
    s.apply(newer(2, 2, "alpha2 revised common"))
    s.tombstone(PUB, SID.format(n=3), T0 + timedelta(days=4))
    stats = rig.worker().drain()
    assert stats.dead == 0 and stats.retried == 0 and stats.vectors_computed == 2
    assert (
        rig.validate().ok
    )  # ids, version_seq, hashes, engine versions, tombstones, scope, vectors
    assert sorted(rig.hits("common")) == [SID.format(n=1), SID.format(n=2)]
    # doc1: 1 done; doc2: v2 done + v1 superseded; doc3: tombstone done + v1 superseded
    assert rig.statuses() == {"pending": 0, "leased": 0, "done": 3, "superseded": 2, "dead": 0}
    tomb = rig.doc(3)["_source"]
    assert tomb["tombstoned"] is True and tomb["content"] == "" and "embedding" not in tomb
    rec = s.get_by_id(rid(s, 2))
    assert rec is not None and (rec.indexed_version_seq, rec.indexed_index) == (
        2,
        rig.backend.index_name,
    )
    assert rig.doc(2)["_version"] == 2 and s.counts()["pending_projection"] == 0


def test_a_drained_queue_means_nothing_further_happens_and_a_second_run_is_a_noop(rig: Rig) -> None:
    rig.store.apply(doc_draft(1))
    rig.worker().drain()
    again = rig.worker().drain()
    assert again.claimed == 0 and rig.validate().ok


# =============================================================================== crashes
def test_crash_right_after_claim_loses_nothing(rig: Rig) -> None:
    for n in (1, 2, 3):
        rig.store.apply(doc_draft(n))
    with pytest.raises(SimulatedCrash):
        rig.worker(hooks={"after_claim": crash}).drain()
    assert rig.statuses()["leased"] == 3 and rig.backend.vector_coverage() == (
        0,
        0,
    )  # nothing indexed
    assert rig.worker().drain().claimed == 0  # live leases are respected: no stealing
    rig.expire_leases()
    stats = rig.worker().drain()
    assert stats.done == 3 and rig.validate().ok


def test_crash_between_the_index_write_and_the_ack_recovers_idempotently(rig: Rig) -> None:
    rig.store.apply(doc_draft(1, "alpha crashy"))
    with pytest.raises(SimulatedCrash):
        rig.worker(hooks={"before_ack": crash}).drain()
    assert rig.doc(1)["_version"] == 1  # the engine already holds the document...
    r = rig.store.get_by_id(rid(rig.store))
    assert (
        r is not None and r.indexed_version_seq is None
    )  # ...but PostgreSQL never acknowledged it
    assert rig.statuses()["leased"] == 1
    rig.expire_leases()
    stats = rig.worker().drain()
    assert stats.done == 1 and stats.dead == 0  # replay hit the duplicate path and acknowledged
    rig.backend.refresh()
    assert (
        rig.os_client.count(index=rig.backend.index_name)["count"] == 1
    )  # still exactly one document
    assert rig.doc(1)["_version"] == 1 and rig.validate().ok
    r = rig.store.get_by_id(rid(rig.store))
    assert r is not None and r.indexed_version_seq == 1


def test_crash_before_the_index_write_leaves_the_index_untouched_until_recovery(rig: Rig) -> None:
    rig.store.apply(doc_draft(1))
    with pytest.raises(SimulatedCrash):
        rig.worker(hooks={"before_index_write": crash}).drain()
    assert not rig.os_client.exists(index=rig.backend.index_name, id=str(rid(rig.store)))
    rig.expire_leases()
    assert rig.worker().drain().done == 1 and rig.validate().ok


def test_a_worker_that_lost_its_lease_cannot_ack_or_disturb_the_new_owner(rig: Rig) -> None:
    rig.store.apply(doc_draft(1, "alpha slow"))
    gate_in, gate_out = threading.Event(), threading.Event()

    def slow_then_expire() -> None:
        gate_in.set()
        assert gate_out.wait(20)

    out: dict[str, Any] = {}
    slow = rig.worker(hooks={"before_ack": slow_then_expire})
    t = threading.Thread(target=lambda: out.setdefault("stats", slow.drain()))
    t.start()
    assert gate_in.wait(20)  # the slow worker has written to the index and is about to ack
    rig.expire_leases()  # its lease expires; a second worker takes over and finishes the job
    fast = rig.worker().drain()
    assert fast.done == 1
    gate_out.set()
    t.join(30)
    assert out["stats"].lease_lost == 1 and out["stats"].done == 0  # the late ack was refused
    assert rig.validate().ok and rig.statuses()["done"] == 1


# =============================================================================== backend failure
def test_search_backend_outage_retries_with_backoff_then_dead_letters_then_requeue_recovers(
    rig: Rig,
) -> None:
    dead_client = OpenSearch(
        hosts=["http://127.0.0.1:1"], timeout=1, max_retries=0
    )  # nothing listens
    broken = OpenSearchBackend(dead_client, rig.backend.alias, model_key=FIXTURE_MODEL_KEY)
    rig.store.apply(doc_draft(1, "alpha outage"))
    slow = OutboxConfig(lease_seconds=30, max_attempts=3, backoff_base_s=600, backoff_cap_s=600)
    w = rig.worker(backend=broken, outbox=slow)
    first = w.run_once()
    assert first.retried == 1 and first.done == 0 and first.errors["BackendUnavailable"] == 1
    e = events(rig.store)[0]
    assert e["status"] == "pending" and e["last_error_code"] == "BackendUnavailable"
    gap = (e["next_attempt_at"] - e["updated_at"]).total_seconds()
    assert 400 < gap <= 600  # exponential backoff with downward jitter, capped: not hot-looped
    assert w.run_once().claimed == 0  # backing off: nothing is due
    for _ in range(2):
        rig.make_due()
        w.run_once()
    dead = events(rig.store)[0]
    assert dead["status"] == "dead" and dead["terminal_reason"].startswith(
        "max_attempts:BackendUnavailable"
    )
    assert dead["attempts"] == 3
    r = rig.store.get_by_id(rid(rig.store))
    assert (
        r is not None and r.indexed_version_seq is None
    )  # never acknowledged, never half-recorded
    # the engine comes back: an explicit operator requeue is the (only) way out of the dead letter
    assert Outbox(rig.store.conn, "op").requeue_dead() == 1
    assert rig.worker().drain().done == 1 and rig.validate().ok


def test_a_transient_failure_succeeds_on_retry_without_duplicating_or_losing_work(rig: Rig) -> None:
    rig.store.apply(doc_draft(1, "alpha flaky"))
    real = rig.backend.index_records
    calls = {"n": 0}

    def flaky(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            from contextforge.search.backend import BackendTimeout

            raise BackendTimeout("injected")
        return real(*a, **k)

    rig.backend.index_records = flaky  # type: ignore[method-assign]
    w = rig.worker()
    assert w.run_once().retried == 1
    rig.make_due()
    assert w.run_once().done == 1 and calls["n"] == 2
    assert rig.validate().ok and events(rig.store)[0]["attempts"] == 2


# =============================================================================== ordering semantics
def test_an_old_event_never_regresses_the_index_because_the_authority_is_re_read(rig: Rig) -> None:
    rig.store.apply(doc_draft(1, "alpha first"))
    rig.store.apply(newer(1, 2, "alpha second"))
    rig.store.apply(newer(1, 3, "alpha third"))
    w = rig.worker(batch=1)  # the claimed event is the version-1 one while the authority is at 3
    s = w.run_once()
    assert s.superseded == 1 and s.done == 0
    assert rig.doc(1)["_version"] == 3 and rig.doc(1)["_source"]["content"] == "alpha third"
    assert {e["status"] for e in events(rig.store)} == {"superseded"}  # v2/v3 events were coalesced
    ob = Outbox(rig.store.conn, "replay")  # a stale replay of version 1 arrives later
    assert ob.enqueue(rid(rig.store), PUB, 1, "reconcile", "upsert")
    w.drain()
    assert rig.doc(1)["_version"] == 3 and rig.validate().ok  # nothing went backwards


def test_duplicate_and_reordered_events_converge_to_the_latest_version(rig: Rig) -> None:
    for v in (1, 2, 3):
        rig.store.apply(newer(1, v, f"alpha v{v}"))
    ob = Outbox(rig.store.conn, "dup")
    for v in (3, 1, 2, 3, 1):  # duplicates and out-of-order replays of every version
        ob.enqueue(rid(rig.store), PUB, v, "reconcile", "upsert")
    rig.worker().drain()
    assert rig.doc(1)["_version"] == 3 and rig.doc(1)["_source"]["content"] == "alpha v3"
    assert rig.validate().ok and rig.statuses()["pending"] == 0 and rig.statuses()["dead"] == 0


def test_a_tombstone_is_a_durable_versioned_document_that_late_events_cannot_undo(rig: Rig) -> None:
    rig.store.apply(doc_draft(1, "alpha secretword"))
    rig.worker().drain()
    assert rig.hits("secretword") == [SID.format(n=1)]
    rig.store.tombstone(PUB, SID.format(n=1), T0 + timedelta(days=2))
    rig.worker().drain()
    assert rig.hits("secretword") == []  # not searchable
    src = rig.doc(1)["_source"]
    assert (
        src["tombstoned"] is True
        and src["content"] == ""
        and src["title"] == ""
        and "embedding" not in src
    )
    assert rig.doc(1)["_version"] == 2  # a real versioned document, not an engine delete
    ob = Outbox(rig.store.conn, "late")
    ob.enqueue(rid(rig.store), PUB, 1, "reconcile", "upsert")  # a late old-version event
    rig.worker().drain()
    assert rig.hits("secretword") == [] and rig.doc(1)["_version"] == 2
    # the old content is not in the old record's authority either: replaying the old upsert is STALE
    assert rig.store.apply(doc_draft(1, "alpha secretword")).outcome.value == "stale"
    # A rebuilt generation contains the tombstone, and the engine itself refuses the old version:
    gen2 = OpenSearchBackend(
        rig.os_client, rig.backend.alias, model_key=FIXTURE_MODEL_KEY, generation=2
    )
    try:
        lifecycle.build_generation(rig.store, gen2, require_vectors=True)
        old = rig.store.get_by_id(rid(rig.store))
        assert old is not None and old.tombstoned
        v1 = old.model_copy(update={"tombstoned": False, "version_seq": 1})
        res = gen2.index_records([v1])[0]  # an attempted resurrection write of version 1
        assert res.outcome.value in {"stale", "error"}  # never "indexed"
        assert (
            gen2.get_docs([str(old.record_id)], "tombstoned")[str(old.record_id)]["_source"][
                "tombstoned"
            ]
            is True
        )
    finally:
        rig.os_client.indices.delete(index=gen2.index_name, params={"ignore_unavailable": "true"})


def test_out_of_band_loss_of_a_tombstone_document_is_detected_and_repaired_from_the_authority(
    rig: Rig,
) -> None:
    rig.store.apply(doc_draft(1, "alpha gone"))
    rig.worker().drain()
    rig.store.tombstone(PUB, SID.format(n=1), T0 + timedelta(days=2))
    rig.worker().drain()
    rig.os_client.indices.put_settings(
        index=rig.backend.index_name, body={"index.gc_deletes": "0ms"}
    )
    rig.os_client.delete(index=rig.backend.index_name, id=str(rid(rig.store)), refresh=True)  # lost
    time.sleep(1.2)
    rig.os_client.indices.refresh(index=rig.backend.index_name)
    rep = reconcile(rig.store, rig.backend)
    assert rep.findings["missing"] == 1 and rep.enqueued == 1
    rig.worker().drain()
    assert rig.validate().ok and rig.doc(1)["_source"]["tombstoned"] is True
    assert rig.hits("gone") == []  # the authority's tombstone, not the old content, came back


def test_a_genuinely_newer_source_revision_restores_a_tombstoned_record(rig: Rig) -> None:
    rig.store.apply(doc_draft(1, "alpha restored"))
    rig.store.tombstone(PUB, SID.format(n=1), T0 + timedelta(days=2))
    rig.worker().drain()
    assert rig.hits("restored") == []
    assert (
        rig.store.apply(
            doc_draft(1, "alpha restored", version="v0", ts=T0 - timedelta(days=1))
        ).outcome.value
        == "stale"
    )
    assert (
        rig.store.apply(newer(1, 5, "alpha restored again")).outcome.value == "updated"
    )  # newer source time
    rig.worker().drain()
    assert rig.hits("restored") == [SID.format(n=1)] and rig.doc(1)["_version"] == 3
    assert rig.doc(1)["_source"]["tombstoned"] is False and rig.validate().ok


# =============================================================================== stale vectors
def vec_row(store: RecordStore, n: int, seq: int, text: str, scale: float) -> EmbeddingRow:
    rec = store.get_by_id(rid(store, n))
    assert rec is not None
    v = np.zeros(384, dtype=np.float32)
    v[0] = scale
    v[1] = 1.0
    v /= np.linalg.norm(v)
    return EmbeddingRow(
        rec.record_id, FIXTURE_MODEL_KEY,
        input_fingerprint(FIXTURE_MODEL_KEY, text), seq, rec.content_hash if seq == rec.version_seq else "0" * 64,
        384, pack_vector(v), 3, False,
    )  # fmt: skip


def test_an_old_vector_computed_slowly_cannot_replace_a_newer_one(store: RecordStore) -> None:
    store.apply(doc_draft(1, "first text"))
    old_row = vec_row(store, 1, 1, passage_text("Page 1", "first text"), 3.0)  # "computed" for v1
    store.apply(newer(1, 2, "second text"))
    new_row = vec_row(store, 1, 2, passage_text("Page 1", "second text"), 5.0)
    assert store.save_embedding(new_row) is True  # the fast worker finishes first
    assert store.save_embedding(old_row) is False  # the slow one arrives late: rejected
    cached = store.embeddings_for(FIXTURE_MODEL_KEY, [rid(store)])[rid(store)]
    assert cached.record_version_seq == 2 and cached.vector == new_row.vector
    # and the opposite order also converges on the newest
    store.conn.execute("DELETE FROM record_embeddings")
    assert (
        store.save_embedding(vec_row(store, 1, 2, passage_text("Page 1", "second text"), 5.0))
        is True
    )
    assert store.embeddings_for(FIXTURE_MODEL_KEY, [rid(store)])[rid(store)].record_version_seq == 2


def test_worker_discards_a_vector_that_became_stale_while_it_was_computed(rig: Rig) -> None:
    rig.store.apply(doc_draft(1, "alpha original"))
    entered, proceed = threading.Event(), threading.Event()
    calls = {"n": 0}

    class Slow(FixtureEmbedder):
        def embed_passages(self, texts):  # type: ignore[no-untyped-def]
            calls["n"] += 1
            if calls["n"] == 1:
                entered.set()
                assert proceed.wait(20)  # the record changes while this inference "runs"
            return super().embed_passages(texts)

    w = rig.worker(provider=EmbedderProvider(lambda: Slow()))
    out: dict[str, Any] = {}
    t = threading.Thread(target=lambda: out.setdefault("s", w.drain()))
    t.start()
    assert entered.wait(20)
    rig.store.apply(newer(1, 2, "alpha changed"))
    proceed.set()
    t.join(60)
    s = out["s"]
    assert s.vectors_discarded_stale == 1 and s.dead == 0
    assert rig.doc(1)["_version"] == 2 and rig.doc(1)["_source"]["content"] == "alpha changed"
    expected = input_fingerprint(FIXTURE_MODEL_KEY, passage_text("Page 1", "alpha changed"))
    assert rig.doc(1)["_source"]["embedding_fingerprint"] == expected  # the NEW text's vector
    assert rig.validate().ok


# =============================================================================== no partial projection
def test_the_worker_never_indexes_an_active_record_without_its_vector(rig: Rig) -> None:
    rig.store.apply(doc_draft(1, "alpha needs vector"))
    for provider in (None, EmbedderProvider(None)):  # no embedder configured at all
        w = rig.worker(provider=provider, outbox=PATIENT)
        s = w.run_once()
        assert s.done == 0 and s.retried == 1 and s.errors["embedder_unavailable"] == 1
        assert not rig.os_client.exists(index=rig.backend.index_name, id=str(rid(rig.store)))
        rig.make_due()
    assert events(rig.store)[0]["status"] == "pending"  # kept, never acknowledged
    r = rig.store.get_by_id(rid(rig.store))
    assert r is not None and r.indexed_version_seq is None

    class Down:
        def get(self) -> Any:
            raise ModelUnavailable("weights missing")

    rig.worker(
        provider=Down(), outbox=PATIENT
    ).drain()  # model files missing: same, retried within its budget
    assert not rig.os_client.exists(index=rig.backend.index_name, id=str(rid(rig.store)))
    rig.make_due()
    assert (
        rig.worker().drain().done == 1 and rig.validate().ok
    )  # the embedder returns: it completes


def test_an_embedder_for_the_wrong_model_is_a_dead_letter_not_a_silent_mix(rig: Rig) -> None:
    class Other(FixtureEmbedder):
        model_key = "some-other-model@1+r1"

    rig.store.apply(doc_draft(1))
    s = rig.worker(provider=EmbedderProvider(lambda: Other())).drain()
    assert s.dead == 1 and events(rig.store)[0]["terminal_reason"] == "model_mismatch"
    assert rig.store.embedding_coverage(FIXTURE_MODEL_KEY)["current"] == 0


def test_a_legacy_lexical_only_projection_is_detected_and_repaired_only_by_a_new_generation(
    rig: Rig,
) -> None:
    rig.store.apply(doc_draft(1, "alpha legacy partial"))
    assert project_pending(rig.store, rig.backend, allow_missing_vectors=True).outcomes == {
        "indexed": 1
    }
    rig.backend.refresh()
    rep = reconcile(rig.store, rig.backend, repair=False)
    assert rep.findings["vector_mismatch"] == 1 and rep.requires_rebuild == 1  # honestly flagged
    embed_pending(rig.store, FixtureEmbedder())
    # An external-version write cannot enrich the same-version document: the worker says so.
    Outbox(rig.store.conn, "rc").enqueue(rid(rig.store), PUB, 1, "reconcile", "upsert")
    s = rig.worker().drain()
    assert (
        s.dead == 2 and s.done == 0
    )  # the change event the legacy path left pending, plus the reconcile one
    assert (
        events(rig.store, status="dead")[0]["terminal_reason"] == "index_conflict_requires_repair"
    )
    assert rig.doc(1)["_source"].get("embedding_model") is None  # untouched, not pretend-fixed
    # The designed repair: rebuild into a NEW physical index of the same schema, validate, publish.
    gen2 = OpenSearchBackend(
        rig.os_client, rig.backend.alias, model_key=FIXTURE_MODEL_KEY, generation=2
    )
    try:
        r = lifecycle.build_validate_publish(rig.store, gen2, require_vectors=True, publish=True)
        assert r["validation"].ok and r["published"]["after"] == [gen2.index_name]
        assert lifecycle.validate_generation(rig.store, gen2, require_vectors=True).ok
        assert reconcile(rig.store, gen2, repair=False).clean
        # a worker bound to the new generation continues normally
        rig.store.apply(newer(1, 2, "alpha legacy after repair"))
        w2 = IndexingWorker(
            rig.dsn, gen2, EmbedderProvider(lambda: FixtureEmbedder()), WorkerConfig(outbox=FAST)
        )
        Outbox(rig.store.conn, "op").requeue_dead()
        assert (
            w2.drain().dead == 0
            and lifecycle.validate_generation(rig.store, gen2, require_vectors=True).ok
        )
        # the old-generation worker now fails closed instead of writing to a non-serving index
        w_old = rig.worker()
        rig.store.apply(newer(1, 3, "alpha legacy after repair again"))
        s_old = w_old.drain()
        assert s_old.done == 0 and s_old.errors["generation_changed"] >= 1
    finally:
        rig.os_client.indices.delete(index=gen2.index_name, params={"ignore_unavailable": "true"})


# =============================================================================== generation fencing
def test_workers_stand_down_while_a_generation_operation_holds_the_lock(rig: Rig) -> None:
    rig.store.apply(doc_draft(1))
    with lifecycle.generation_exclusive(rig.store.conn, wait_s=1):
        s = rig.worker().run_once()
    assert s.generation_blocked == 1 and s.done == 0 and s.released == 0
    e = events(rig.store)[0]
    assert e["status"] == "pending" and e["attempts"] == 0  # no attempt was consumed by waiting
    assert not rig.os_client.exists(index=rig.backend.index_name, id=str(rid(rig.store)))
    assert rig.worker().drain().done == 1


def test_an_alias_swap_waits_for_in_flight_writes_and_is_refused_while_they_hold_the_lock(
    rig: Rig,
) -> None:
    rig.store.apply(doc_draft(1, "alpha fenced"))
    embed_pending(rig.store, FixtureEmbedder())
    inside, go = threading.Event(), threading.Event()

    def hold() -> None:
        inside.set()
        assert go.wait(20)

    w = rig.worker(hooks={"before_index_write": hold})
    t = threading.Thread(target=w.drain)
    t.start()
    assert inside.wait(20)  # the worker holds the shared generation lock mid-write
    gen2 = OpenSearchBackend(
        rig.os_client, rig.backend.alias, model_key=FIXTURE_MODEL_KEY, generation=2
    )
    try:
        with pytest.raises(lifecycle.GenerationBusy):
            lifecycle.build_validate_publish(
                rig.store, gen2, require_vectors=True, publish=True, wait_s=0.5
            )
        assert lifecycle.alias_targets(rig.os_client, rig.backend.alias) == [rig.backend.index_name]
        go.set()
        t.join(30)
        r = lifecycle.build_validate_publish(
            rig.store, gen2, require_vectors=True, publish=True, wait_s=10
        )
        assert r["validation"].ok and lifecycle.alias_targets(rig.os_client, rig.backend.alias) == [
            gen2.index_name
        ]
    finally:
        go.set()
        rig.os_client.indices.delete(index=gen2.index_name, params={"ignore_unavailable": "true"})


def test_a_change_made_while_a_generation_is_being_built_is_caught_and_the_build_repeats(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.apply(doc_draft(1, "alpha before build"))
    rig.worker().drain()
    gen2 = OpenSearchBackend(
        rig.os_client, rig.backend.alias, model_key=FIXTURE_MODEL_KEY, generation=2
    )
    real_build, calls = lifecycle.build_generation, {"n": 0}

    def racing_build(*a: Any, **k: Any) -> Any:
        rep = real_build(*a, **k)  # the new generation is built from version 1 ...
        calls["n"] += 1
        if calls["n"] == 1:  # ... then a change lands and the serving worker projects it
            rig.store.apply(newer(1, 2, "alpha changed during build"))
            rig.worker().drain()
        return rep

    monkeypatch.setattr(lifecycle, "build_generation", racing_build)
    try:
        r = lifecycle.build_validate_publish(
            rig.store, gen2, require_vectors=False, publish=True, attempts=3
        )
        assert calls["n"] == 2 and r["attempt"] == 2  # the first validation failed: it was repeated
        assert r["validation"].ok
        doc = rig.os_client.get(index=gen2.index_name, id=str(rid(rig.store)))
        assert doc["_version"] == 2 and doc["_source"]["content"] == "alpha changed during build"
    finally:
        rig.os_client.indices.delete(index=gen2.index_name, params={"ignore_unavailable": "true"})


# =============================================================================== restart + concurrency
def test_two_workers_and_concurrent_writers_converge_with_no_lost_update(rig: Rig) -> None:
    docs = list(range(1, 25))
    for n in docs:
        rig.store.apply(doc_draft(n, f"alpha{n} base"))
    stop = threading.Event()
    workers = [rig.worker(batch=4) for _ in range(2)]
    threads = [threading.Thread(target=w.loop) for w in workers]
    for t in threads:
        t.start()
    ver = {n: 1 for n in docs}
    lock = threading.Lock()

    def writer(seed: int) -> None:
        import random

        rnd = random.Random(seed)
        from contextforge.db.store import connect

        with connect(rig.dsn) as conn:
            s = RecordStore(conn)
            for _ in range(60):
                n = rnd.choice(docs)
                with lock:
                    ver[n] += 1
                    v = ver[n]
                s.apply(newer(n, v, f"alpha{n} rev{v}"))

    with_writers = [threading.Thread(target=writer, args=(i,)) for i in range(3)]
    for t in with_writers:
        t.start()
    for t in with_writers:
        t.join(120)
    time.sleep(1.0)
    for w in workers:
        w.stop.set()
    for t in threads:
        t.join(60)
    stop.set()
    rig.expire_leases()
    rig.worker().drain()
    assert rig.validate().ok
    assert rig.statuses()["dead"] == 0 and rig.statuses()["pending"] == 0
    for n in docs:  # the winner of every race is the highest accepted version
        rec = rig.store.get_by_id(rid(rig.store, n))
        assert rec is not None and rig.doc(n)["_version"] == rec.version_seq


def test_graceful_shutdown_releases_unstarted_claims_without_penalty(rig: Rig) -> None:
    for n in range(1, 6):
        rig.store.apply(doc_draft(n))
    w = rig.worker(batch=5)
    seen = {"n": 0}

    def stop_after_first() -> None:
        seen["n"] += 1
        if seen["n"] == 1:
            w.stop.set()

    w._hooks["before_index_write"] = stop_after_first
    s = w.run_once()
    assert s.done == 1 and s.released == 4  # the record in progress finished; the rest handed back
    open_events = [e for e in events(rig.store) if e["status"] == "pending"]
    assert len(open_events) == 4 and all(e["attempts"] == 0 for e in open_events)
    rig.worker().drain()
    assert rig.validate().ok


@pytest.fixture
def fresh_backend(os_client: OpenSearch) -> Iterator[Callable[[], OpenSearchBackend]]:
    made: list[OpenSearchBackend] = []

    def make() -> OpenSearchBackend:
        b = OpenSearchBackend(
            os_client, f"cf-test-{secrets.token_hex(4)}", model_key=FIXTURE_MODEL_KEY
        )
        b.ensure_index()
        made.append(b)
        return b

    yield make
    for b in made:
        os_client.indices.delete(index=b.index_name, params={"ignore_unavailable": "true"})


op = st.one_of(
    st.tuples(st.just("apply"), st.integers(0, 3), st.integers(1, 6)),
    st.tuples(st.just("tomb"), st.integers(0, 3), st.integers(1, 6)),
    st.tuples(st.just("work"), st.integers(1, 4), st.just(0)),
    st.tuples(st.just("crash"), st.integers(1, 3), st.just(0)),
    st.tuples(st.just("expire"), st.just(0), st.just(0)),
)


@settings(max_examples=14, deadline=None, suppress_health_check=list(HealthCheck))
@given(st.lists(op, min_size=4, max_size=30))
def test_any_interleaving_of_changes_workers_crashes_and_expiries_converges_without_resurrection(
    store: RecordStore,
    fresh_backend: Callable[[], OpenSearchBackend],
    pg_dsn: str,
    ops: list[tuple[str, int, int]],
) -> None:
    store.conn.execute(
        "TRUNCATE records, record_versions, record_conflicts, sync_state RESTART IDENTITY CASCADE"
    )
    backend = fresh_backend()
    rig = Rig(store, backend, pg_dsn, backend.client)
    for kind, a, b in ops:
        if kind == "apply":  # versions may arrive in any order: older ones must be STALE
            store.apply(newer(a + 1, b, f"zz{a}x{b} word"))
        elif kind == "tomb":
            with contextlib.suppress(KeyError):  # KeyError: the record was not created yet
                store.tombstone(PUB, SID.format(n=a + 1), T0 + timedelta(days=b, hours=1))
        elif kind == "work":
            rig.worker(batch=a).run_once()
        elif kind == "crash":
            seen = {"n": 0}

            def maybe_crash(limit: int = a, seen: dict[str, int] = seen) -> None:
                seen["n"] += 1
                if seen["n"] >= limit:
                    raise SimulatedCrash

            with contextlib.suppress(SimulatedCrash):
                rig.worker(hooks={"before_ack": maybe_crash}, batch=5).run_once()
        else:
            rig.expire_leases()
    rig.expire_leases()
    rig.make_due()
    final = rig.worker().drain()
    assert final.dead == 0
    report = rig.validate()
    assert report.ok, (
        report.problems
    )  # ids, versions, hashes, tombstones, vectors all equal the authority
    # zero resurrection: nothing the authority has tombstoned is searchable, and no index document
    # holds an older version than the authority
    for r in store.page_records(None, 100):
        n = int(r.draft.source_id.split("/p")[1].split(".")[0])
        assert rig.doc(n)["_version"] == r.version_seq
        if r.tombstoned:
            assert r.draft.source_id not in rig.hits("word")  # a deleted record never resurfaces


WORKER_PROCESS = """
import os, time
from opensearchpy import OpenSearch
from contextforge.outbox import OutboxConfig
from contextforge.retrieval.service import EmbedderProvider
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.worker import IndexingWorker, WorkerConfig
from tests.fakes import FIXTURE_MODEL_KEY, FixtureEmbedder

backend = OpenSearchBackend(OpenSearch(hosts=[os.environ["OS_URL"]]), os.environ["ALIAS"],
                            model_key=FIXTURE_MODEL_KEY)
def stall():                      # the engine already holds the document; the ack never happens
    open(os.environ["MARKER"], "w").write("written")
    time.sleep(120)
IndexingWorker(os.environ["DSN"], backend, EmbedderProvider(lambda: FixtureEmbedder()),
               WorkerConfig(outbox=OutboxConfig(lease_seconds=30)),
               hooks={"before_ack": stall}).drain()
"""


def test_a_real_worker_process_killed_with_sigkill_between_write_and_ack_recovers(
    rig: Rig, tmp_path: Any, os_url: str
) -> None:
    import os
    import signal
    import subprocess
    import sys
    from pathlib import Path

    rig.store.apply(doc_draft(1, "alpha sigkill victim"))
    marker = tmp_path / "marker"
    env = {
        **os.environ,
        "DSN": rig.dsn, "OS_URL": os_url, "ALIAS": rig.backend.alias, "MARKER": str(marker),
    }  # fmt: skip
    root = Path(__file__).resolve().parents[2]
    proc = subprocess.Popen(
        [sys.executable, "-c", WORKER_PROCESS], cwd=root, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        deadline = time.time() + 60
        while not marker.exists():
            assert proc.poll() is None and time.time() < deadline, "worker did not reach the stall"
            time.sleep(0.05)
        proc.send_signal(signal.SIGKILL)  # a genuine, uncatchable process death
        proc.wait(10)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == -signal.SIGKILL
    rig.backend.refresh()
    assert rig.doc(1)["_version"] == 1  # the write reached the engine ...
    r = rig.store.get_by_id(rid(rig.store))
    assert r is not None and r.indexed_version_seq is None  # ... but was never acknowledged
    assert rig.statuses()["leased"] == 1
    rig.expire_leases()  # (the lease would lapse by itself after 30 s)
    s = rig.worker().drain()
    assert s.done == 1 and s.dead == 0
    assert rig.validate().ok and rig.os_client.count(index=rig.backend.index_name)["count"] == 1
