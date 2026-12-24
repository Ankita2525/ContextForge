"""Pure-logic tests for Phase 3 (no database, no search engine)."""

from __future__ import annotations

import random
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from contextforge.cli import build_parser
from contextforge.config import Settings
from contextforge.outbox import OutboxConfig, backoff_seconds
from contextforge.reconcile import (
    QUARANTINE,
    REPAIRABLE,
    REQUIRES_REBUILD,
    ReconcileReport,
    classify,
)
from contextforge.retrieval.embeddings import input_fingerprint, passage_text
from contextforge.search.backend import IndexOutcome, VectorPayload
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.worker import HOOKS, IndexingWorker, SimulatedCrash, WorkerConfig, WorkerStats
from tests.fakes import FIXTURE_MODEL_KEY
from tests.unit.test_mapping_and_query import stored
from tests.unit.test_opensearch_backend_stub import StubClient, vbackend


# ----------------------------------------------------------------------------- backoff
@given(st.integers(1, 40), st.floats(0.0, 1.0))
def test_backoff_never_exceeds_the_cap_and_never_goes_negative(attempts: int, r: float) -> None:
    cfg = OutboxConfig(backoff_base_s=2.0, backoff_cap_s=300.0, jitter=0.2)
    d = backoff_seconds(attempts, cfg, rng=lambda: r)
    assert 0 < d <= cfg.backoff_cap_s


def test_backoff_doubles_until_the_cap_and_jitter_only_shortens() -> None:
    cfg = OutboxConfig(backoff_base_s=2.0, backoff_cap_s=20.0, jitter=0.2)
    no_jitter = [backoff_seconds(a, cfg, rng=lambda: 0.0) for a in range(1, 8)]
    assert no_jitter == [2.0, 4.0, 8.0, 16.0, 20.0, 20.0, 20.0]
    worst = [backoff_seconds(a, cfg, rng=lambda: 1.0) for a in range(1, 8)]
    assert all(w == pytest.approx(n * 0.8) for w, n in zip(worst, no_jitter, strict=True))
    assert backoff_seconds(3, cfg, rng=random.Random(5).random) == backoff_seconds(
        3, cfg, rng=random.Random(5).random
    )  # deterministic for a seeded source
    with pytest.raises(ValueError):
        backoff_seconds(0, cfg)


# ----------------------------------------------------------------------------- reconcile policy
def doc(rec: Any, **over: Any) -> dict[str, Any]:
    key = FIXTURE_MODEL_KEY
    fp = input_fingerprint(key, passage_text(rec.draft.title, rec.draft.content))
    src = {
        "version_seq": rec.version_seq, "content_hash": rec.content_hash, "tombstoned": False,
        "corpus_id": "public", "visibility": "public", "acl_principals": [],
        "embedding_model": key, "embedding_fingerprint": fp,
    }  # fmt: skip
    version = over.pop("_version", rec.version_seq)
    src.update(over)
    return {"_version": version, "_source": src}


def be() -> OpenSearchBackend:
    return vbackend(StubClient(), model_key=FIXTURE_MODEL_KEY)


def test_every_finding_has_exactly_one_policy_and_a_matching_classification() -> None:
    rec = stored()
    b = be()
    assert classify(rec, doc(rec), b) is None
    cases = {
        "missing": None,
        "stale": doc(rec, version_seq=rec.version_seq - 1, _version=rec.version_seq - 1),
        "ahead": doc(rec, version_seq=rec.version_seq + 1, _version=rec.version_seq + 1),
        "engine_version": doc(rec, _version=rec.version_seq + 5),
        "hash_conflict": doc(rec, content_hash="0" * 64),
        "tombstone_mismatch": doc(rec, tombstoned=True),
        "scope_mismatch": doc(rec, visibility="restricted"),
        "vector_mismatch": doc(rec, embedding_fingerprint="0" * 64),
    }
    for expected, d in cases.items():
        assert classify(rec, d, b) == expected, expected
    assert (
        classify(rec, doc(rec, embedding_model=None, embedding_fingerprint=None), b)
        == "vector_mismatch"
    )
    assert classify(rec, doc(rec, acl_principals=["user:alice"]), b) == "scope_mismatch"
    policy = [REPAIRABLE, REQUIRES_REBUILD, QUARANTINE]
    names = set(cases) - {"missing"} | {"missing"}
    assert all(sum(n in grp for grp in policy) == 1 for n in names)  # one policy each, no overlap


def test_a_tombstone_must_not_carry_a_vector() -> None:
    rec = stored(tombstoned=True)
    b = be()
    assert (
        classify(
            rec, doc(rec, tombstoned=True, embedding_model=None, embedding_fingerprint=None), b
        )
        is None
    )
    assert classify(rec, doc(rec, tombstoned=True), b) == "vector_mismatch"


def test_a_v2_backend_does_not_demand_vectors() -> None:
    rec = stored()
    v2 = OpenSearchBackend(StubClient(), "cf-unit", schema_version=2)  # type: ignore[arg-type]
    d = doc(rec, embedding_model=None, embedding_fingerprint=None)
    assert classify(rec, d, v2) is None


def test_report_semantics() -> None:
    r = ReconcileReport()
    assert r.clean and r.requires_rebuild == 0
    r.findings.update({"stale": 2, "hash_conflict": 1, "ahead": 3})
    assert not r.clean and r.requires_rebuild == 1 and r.quarantined == 3
    assert r.as_dict()["enqueued_for_repair"] == 0


# ----------------------------------------------------------------------------- vector-aware duplicate
def test_same_version_same_hash_but_different_vector_is_a_conflict_not_a_duplicate() -> None:
    c = StubClient()
    rec = stored()
    c.bulk_statuses = [409]
    payload = VectorPayload(FIXTURE_MODEL_KEY, "a" * 64, tuple([0.05] * 384))

    def mget(rec_fp: str | None) -> None:
        c.mget_docs = [
            {
                "_id": str(rec.record_id),
                "found": True,
                "_version": rec.version_seq,
                "_source": {
                    "version_seq": rec.version_seq,
                    "content_hash": rec.content_hash,
                    "embedding_fingerprint": rec_fp,
                },
            }
        ]

    b = vbackend(c, model_key=FIXTURE_MODEL_KEY)
    mget("a" * 64)  # identical document including its vector: a genuine duplicate
    assert b.index_records([rec], {rec.record_id: payload})[0].outcome is IndexOutcome.DUPLICATE
    mget(None)  # same version and text, vector missing: external versions cannot enrich it
    res = b.index_records([rec], {rec.record_id: payload})[0]
    assert res.outcome is IndexOutcome.CONFLICT and res.detail == "vector_missing_or_different"
    mget("b" * 64)
    assert b.index_records([rec], {rec.record_id: payload})[0].outcome is IndexOutcome.CONFLICT
    mget(None)  # without a payload (v2 or tombstone) the hash alone decides, as before
    assert b.index_records([rec])[0].outcome is IndexOutcome.DUPLICATE


# ----------------------------------------------------------------------------- worker plumbing
def test_worker_rejects_unknown_fault_hooks_and_crash_is_not_catchable_as_exception() -> None:
    with pytest.raises(ValueError, match="unknown fault hooks"):
        IndexingWorker("postgresql://x", None, None, hooks={"nope": lambda: None})  # type: ignore[arg-type]
    assert set(HOOKS) == {"after_claim", "before_index_write", "after_index_write", "before_ack"}
    assert not issubclass(SimulatedCrash, Exception)  # no `except Exception` can swallow a crash


def test_worker_stats_merge_and_serialise_without_ids_or_content() -> None:
    a, b = WorkerStats(claimed=2, done=1), WorkerStats(claimed=3, retried=2, embed_ms=5.5)
    a.errors["BackendUnavailable"] += 1
    b.errors["BackendUnavailable"] += 2
    a.merge(b)
    d = a.as_dict()
    assert d["claimed"] == 5 and d["done"] == 1 and d["retried"] == 2 and d["embed_ms"] == 5.5
    assert d["errors"] == {"BackendUnavailable": 3}
    assert WorkerConfig().batch_size == 10 and WorkerConfig().outbox.max_attempts == 6


# ----------------------------------------------------------------------------- CLI and config
@pytest.mark.parametrize(
    "argv",
    [
        ["worker", "run-once"], ["worker", "drain", "--batch-size", "5"], ["worker", "loop", "--concurrency", "2"],
        ["worker", "status"], ["outbox", "requeue", "--limit", "5", "--reason", "x"],
        ["outbox", "prune", "--older-than-days", "7"], ["outbox", "backfill", "--all"],
        ["reconcile", "--no-repair", "--limit", "10", "--max-batches", "2", "--verify"],
        ["ops", "status"], ["ingest", "git-docs", "--reconcile-deletions", "--max-delete-fraction", "0.1"],
        ["eval", "identity"], ["eval", "freeze-supplement", "--note", "n"], ["eval", "compare", "a", "b"],
    ],
)  # fmt: skip
def test_new_commands_parse(argv: list[str]) -> None:
    build_parser().parse_args(argv)


def test_dangerous_commands_need_explicit_flags() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["outbox", "backfill"])  # --all is mandatory
    with pytest.raises(SystemExit):
        build_parser().parse_args(["outbox", "prune"])  # an age is mandatory: no default purge


@pytest.mark.parametrize(
    "env",
    [{"worker_batch_size": 0}, {"worker_concurrency": 9}, {"worker_lease_seconds": 1},
     {"worker_max_attempts": 0}, {"worker_backoff_base_s": 10, "worker_backoff_cap_s": 5}],
)  # fmt: skip
def test_worker_settings_are_bounded(env: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, **env)  # type: ignore[call-arg]
