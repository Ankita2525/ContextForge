"""Durable indexing worker: outbox events -> verified, versioned search projections.

Per event batch (see ``outbox.py`` for the queue semantics):

1. **Claim** a bounded batch (commits at once; no row lock or transaction is held afterwards).
2. **Re-read the authority** for each record: the event only says "this record changed". The
   current server-side version is what gets projected, never data carried by (or implied by) an
   old event. Events for the same record in one batch are coalesced.
3. **Vector (v3 indexes):** the exact current embedding is used; if missing it is computed
   *outside any database transaction* and stored with a version/hash-guarded write (a slow worker
   with an old vector can never replace a newer one). A record that moves while its vector is
   computed is simply re-read. No vector -> no write: an active record on a vector-capable index
   is never indexed lexical-only by the worker, and the event is retried, not acknowledged.
4. **Write** with the engine's external version = ``version_seq`` under the shared generation
   lock (so an alias swap/rebuild cannot interleave), after confirming the alias still serves this
   worker's generation. Tombstones are written as ordinary versioned documents with no content or
   vector; the worker never issues engine deletes, so engine delete-version expiry cannot revive
   old content.
5. **Acknowledge** only after the write: INDEXED and DUPLICATE (identical version, hash *and*
   vector fingerprint) are success; a lower-version event is ``superseded`` by the projected
   current one. STALE/CONFLICT mean the index disagrees with the authority in a way a retry cannot
   fix: they become dead letters for ``reconcile``/rebuild. Engine/network errors retry with
   exponential backoff and jitter, then dead-letter.

Crash model: a worker that dies at any point leaves its leases to expire; the next claimer redoes
the work and the external-version rule makes the redo idempotent (a crash between the index write
and the ack yields a DUPLICATE on replay). A worker that lost its lease cannot ack or touch
bookkeeping (fencing token + database-clock expiry).
"""

from __future__ import annotations

import logging
import random
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from opensearchpy import exceptions as osx

from contextforge.db.store import EmbeddingRow, RecordStore
from contextforge.domain import StoredRecord
from contextforge.outbox import Lease, Outbox, OutboxConfig, backoff_seconds
from contextforge.retrieval.embeddings import (
    EmbeddingError,
    ModelUnavailable,
    input_fingerprint,
    pack_vector,
    passage_text,
    unpack_vector,
    validate_vector,
)
from contextforge.retrieval.service import EmbedderProvider
from contextforge.search.backend import (
    BackendError,
    IndexOutcome,
    ModelMismatch,
    VectorPayload,
)
from contextforge.search.lifecycle import (
    alias_targets,
    release_shared_generation_lock,
    try_shared_generation_lock,
)
from contextforge.search.opensearch_backend import OpenSearchBackend

log = logging.getLogger("contextforge.worker")

HOOKS = ("after_claim", "before_index_write", "after_index_write", "before_ack")


class SimulatedCrash(BaseException):
    """Raised only by test fault hooks. Derives from BaseException so no handler swallows it."""


@dataclass
class WorkerConfig:
    batch_size: int = 10
    concurrency: int = 1
    poll_interval_s: float = 1.0
    safety_margin_s: float = 2.0  # stop starting new records this close to lease expiry
    max_reads: int = 3  # re-reads of a record that keeps changing under us
    outbox: OutboxConfig = field(default_factory=OutboxConfig)


@dataclass
class WorkerStats:
    claimed: int = 0
    done: int = 0
    superseded: int = 0
    retried: int = 0
    dead: int = 0
    lease_lost: int = 0
    released: int = 0
    generation_blocked: int = 0
    vectors_computed: int = 0
    vectors_discarded_stale: int = 0
    embed_ms: float = 0.0
    index_ms: float = 0.0
    errors: Counter[str] = field(default_factory=Counter)

    def merge(self, other: WorkerStats) -> None:
        for name in (
            "claimed", "done", "superseded", "retried", "dead", "lease_lost", "released",
            "generation_blocked", "vectors_computed", "vectors_discarded_stale",
        ):  # fmt: skip
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.embed_ms += other.embed_ms
        self.index_ms += other.index_ms
        self.errors.update(other.errors)

    def as_dict(self) -> dict[str, object]:
        d: dict[str, object] = {k: v for k, v in self.__dict__.items() if k != "errors"}
        d["errors"] = dict(self.errors)
        d["embed_ms"] = round(self.embed_ms, 1)
        d["index_ms"] = round(self.index_ms, 1)
        return d


class _Retry(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Dead(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Moved(Exception):
    """The record changed while its vector was being computed: re-read it."""


class IndexingWorker:
    def __init__(
        self,
        dsn: str,
        backend: OpenSearchBackend,
        embedders: EmbedderProvider | None,
        cfg: WorkerConfig | None = None,
        *,
        owner: str | None = None,
        hooks: dict[str, Callable[[], None]] | None = None,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._dsn = dsn
        self._backend = backend
        self._embedders = embedders
        self.cfg = cfg or WorkerConfig()
        self.owner = owner or f"worker-{uuid.uuid4().hex[:8]}"
        self._hooks = hooks or {}
        if unknown := set(self._hooks) - set(HOOKS):
            raise ValueError(f"unknown fault hooks {sorted(unknown)}")
        self._rng = rng
        self.stop = threading.Event()

    # ------------------------------------------------------------------ public API
    def run_once(self) -> WorkerStats:
        """Claim and process one batch per worker thread (bounded by ``concurrency``)."""
        total = WorkerStats()
        n = max(1, self.cfg.concurrency)
        if n == 1:
            total.merge(self._work_batch(0))
            return total
        with ThreadPoolExecutor(max_workers=n, thread_name_prefix="cf-worker") as pool:
            for s in pool.map(self._work_batch, range(n)):
                total.merge(s)
        return total

    def drain(self, max_batches: int = 10_000) -> WorkerStats:
        """Process until nothing is *due* (events backing off stay queued). Returns totals."""
        total = WorkerStats()
        for _ in range(max_batches):
            if self.stop.is_set():
                break
            s = self.run_once()
            total.merge(s)
            if s.claimed == 0:
                break
        return total

    def loop(self) -> WorkerStats:
        """Run until ``stop`` is set; idle polling sleeps ``poll_interval_s`` (interruptible)."""
        total = WorkerStats()
        while not self.stop.is_set():
            s = self.run_once()
            total.merge(s)
            if s.claimed == 0:
                self.stop.wait(self.cfg.poll_interval_s)
        return total

    # ------------------------------------------------------------------ one batch
    def _hook(self, name: str) -> None:
        fn = self._hooks.get(name)
        if fn is not None:
            fn()

    def _work_batch(self, _thread: int) -> WorkerStats:
        stats = WorkerStats()
        with RecordStore.open(self._dsn) as store:
            ob = Outbox(store.conn, f"{self.owner}/{_thread}", self.cfg.outbox)
            leases = ob.claim(self.cfg.batch_size)
            stats.claimed = len(leases)
            if not leases:
                return stats
            budget = min(lease.remaining_s for lease in leases) - self.cfg.safety_margin_s
            started = time.monotonic()
            groups: dict[uuid.UUID, list[Lease]] = {}
            for lease in leases:
                groups.setdefault(lease.record_id, []).append(lease)
            items = list(groups.items())
            for i, (rid, ls) in enumerate(items):
                if self.stop.is_set() or time.monotonic() - started > budget:
                    for _, rest in items[i:]:  # not started: hand them back without a penalty
                        for lease in rest:
                            if ob.release(lease):
                                stats.released += 1
                    break
                self._hook("after_claim")
                self._process_record(store, ob, rid, ls, stats)
        log.info("batch finished", extra={"owner": self.owner, **stats.as_dict()})
        return stats

    # ------------------------------------------------------------------ one record
    def _process_record(
        self, store: RecordStore, ob: Outbox, rid: uuid.UUID, ls: list[Lease], st: WorkerStats
    ) -> None:
        try:
            rec, payload = self._read_and_vector(store, rid, ls, st)
        except _Retry as exc:
            self._fail(ob, ls, exc.code, st)
            return
        except _Dead as exc:
            for lease in ls:
                self._dead(ob, lease, exc.reason, st)
            return
        ahead = [x for x in ls if x.version_seq > rec.version_seq]
        for lease in ahead:  # impossible unless the database was restored from an older state
            self._dead(ob, lease, "event_ahead_of_authority", st)
        ls = [x for x in ls if x.version_seq <= rec.version_seq]
        if not ls:
            return
        conn = store.conn
        if not try_shared_generation_lock(conn):
            st.generation_blocked += 1
            for lease in ls:  # an alias swap/rebuild is validating: wait, no attempt consumed
                ob.release(lease)
            return
        try:
            try:
                targets = alias_targets(self._backend.client, self._backend.alias)
            except osx.OpenSearchException as exc:
                code = (
                    "BackendUnavailable" if isinstance(exc, osx.ConnectionError) else "BackendError"
                )
                self._fail(ob, ls, code, st)
                return
            if targets != [self._backend.index_name]:
                st.errors["generation_changed"] += 1
                self._fail(ob, ls, "generation_changed", st)
                return
            try:
                self._hook("before_index_write")
                t = time.perf_counter()
                results = self._backend.index_records(
                    [rec], {rec.record_id: payload} if payload is not None else None
                )
                st.index_ms += (time.perf_counter() - t) * 1000
                self._hook("after_index_write")
            except ModelMismatch:
                for lease in ls:
                    self._dead(ob, lease, "model_mismatch", st)
                return
            except BackendError as exc:
                self._fail(ob, ls, type(exc).__name__, st)
                return
            res = results[0]
            if res.outcome in (IndexOutcome.INDEXED, IndexOutcome.DUPLICATE):
                self._hook("before_ack")
                self._ack(ob, ls, rec, st)
            elif res.outcome is IndexOutcome.STALE:
                for lease in ls:
                    self._dead(ob, lease, "index_ahead_of_authority", st)
            elif res.outcome is IndexOutcome.CONFLICT:
                for lease in ls:
                    self._dead(ob, lease, "index_conflict_requires_repair", st)
            else:
                self._fail(ob, ls, f"index_error:{res.detail or 'unknown'}", st)
        except Exception as exc:  # unexpected: never ack, retry within the attempt budget
            log.warning("unexpected worker error", extra={"kind": type(exc).__name__})
            self._fail(ob, ls, f"unexpected:{type(exc).__name__}", st)
        finally:
            release_shared_generation_lock(conn)

    def _read_and_vector(
        self, store: RecordStore, rid: uuid.UUID, ls: list[Lease], st: WorkerStats
    ) -> tuple[StoredRecord, VectorPayload | None]:
        for _ in range(self.cfg.max_reads):
            rec = store.get_by_id(rid)  # fresh server-side authority read
            if rec is None:
                raise _Dead("record_missing")
            try:
                return rec, self._vector_payload(store, rec, st)
            except _Moved:
                continue
        raise _Retry("record_changing_too_fast")

    def _vector_payload(
        self, store: RecordStore, rec: StoredRecord, st: WorkerStats
    ) -> VectorPayload | None:
        be = self._backend
        if rec.tombstoned or not be.supports_vectors or be.model_key is None:
            return None  # tombstones carry no content or vector; v2 generations have no vectors
        key = be.model_key
        text = passage_text(rec.draft.title, rec.draft.content)
        fp = input_fingerprint(key, text)
        row = store.embeddings_for(key, [rec.record_id]).get(rec.record_id)
        if (
            row is not None
            and row.record_version_seq == rec.version_seq
            and row.content_hash == rec.content_hash
            and row.input_fingerprint == fp
        ):
            return VectorPayload(
                key,
                fp,
                tuple(
                    float(x) for x in validate_vector(unpack_vector(row.vector, row.dim), row.dim)
                ),
            )
        if self._embedders is None:
            raise _Retry("embedder_unavailable")
        try:
            embedder = self._embedders.get()
            if embedder.model_key != key:
                raise _Dead("model_mismatch")
            t = time.perf_counter()
            res = embedder.embed_passages([text])[0]  # inference: no DB transaction is open
            st.embed_ms += (time.perf_counter() - t) * 1000
            vec = validate_vector(res.vector, embedder.dim)
        except ModelUnavailable:
            raise _Retry("embedder_unavailable") from None
        except EmbeddingError:
            raise _Retry("embedding_failed") from None
        saved = store.save_embedding(
            EmbeddingRow(
                rec.record_id,
                key,
                fp,
                rec.version_seq,
                rec.content_hash,
                embedder.dim,
                pack_vector(vec),
                res.token_count,
                res.truncated,
            )
        )
        if not saved:  # the authority moved past the version we embedded: discard, re-read
            st.vectors_discarded_stale += 1
            raise _Moved
        st.vectors_computed += 1
        return VectorPayload(key, fp, tuple(float(x) for x in vec))

    # ------------------------------------------------------------------ outcomes
    def _ack(self, ob: Outbox, ls: list[Lease], rec: StoredRecord, st: WorkerStats) -> None:
        for lease in ls:
            exact = lease.version_seq == rec.version_seq
            ok = ob.ack(
                lease,
                "done" if exact else "superseded",
                rec.version_seq,
                self._backend.index_name,
                reason=None if exact else f"superseded by projected version {rec.version_seq}",
            )
            if not ok:
                st.lease_lost += 1  # lost the lease: someone else owns the outcome now
            elif exact:
                st.done += 1
            else:
                st.superseded += 1

    def _fail(self, ob: Outbox, ls: list[Lease], code: str, st: WorkerStats) -> None:
        st.errors[code.split(":")[0]] += len(ls)
        for lease in ls:
            if lease.attempts >= self.cfg.outbox.max_attempts:
                self._dead(ob, lease, f"max_attempts:{code}"[:120], st, error_code=code)
            elif ob.retry(lease, code, backoff_seconds(lease.attempts, self.cfg.outbox, self._rng)):
                st.retried += 1
            else:
                st.lease_lost += 1

    def _dead(
        self, ob: Outbox, lease: Lease, reason: str, st: WorkerStats, error_code: str | None = None
    ) -> None:
        if ob.dead(lease, reason, error_code):
            st.dead += 1
            log.error("dead letter", extra={"event_id": lease.event_id, "reason": reason})
        else:
            st.lease_lost += 1
