"""Transactional outbox: leased, fenced, retried work items for the indexing worker.

Semantics (each point is enforced in SQL and covered by a PostgreSQL integration test):

* **Identity.** One row per ``(record_id, version_seq, reason)``. Rows are inserted by the same
  transaction that accepts a record change (``RecordStore``), so a change and its event commit or
  roll back together. Duplicate/stale/conflicting inputs create no event.
* **Claim.** ``FOR UPDATE SKIP LOCKED`` over pending rows and rows whose lease expired, using the
  *database* clock. Claiming commits immediately: no row lock or transaction is held while the
  worker computes or talks to the search engine. Each claim draws a new fencing token from a
  sequence; an expired lease whose attempts are exhausted becomes a dead letter instead.
* **Fencing.** ack/retry/dead/release all require ``status='leased' AND lease_token = <mine>``;
  an ack additionally requires the lease not to have expired by the database clock. A worker that
  lost its lease can therefore neither acknowledge nor change projection bookkeeping.
* **Coalescing.** The worker projects the *current* authority version, whatever the event said.
  Acking records that version durably and marks every other pending event for the record at an
  equal or lower version ``superseded``. Nothing is acknowledged before the index write succeeded.
* **Retry.** Exponential backoff with downward jitter (never exceeds the cap), capped attempts,
  then a durable ``dead`` row with a terminal reason. ``requeue_dead`` is the explicit retry path.
* **Retention.** ``prune`` deletes only ``done``/``superseded`` rows older than N days, in bounded
  batches. Pending, leased and dead rows are never pruned. Rows are a derived work log: the
  authority is the ``records`` table and ``reconcile`` can always rebuild the work.
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg

EVENT_TYPES = {"upsert", "tombstone", "access_change"}


class LeaseLost(RuntimeError):
    """The lease expired or was taken over: this worker may not acknowledge or change anything."""


@dataclass(frozen=True)
class OutboxConfig:
    lease_seconds: float = 60.0
    max_attempts: int = 6
    backoff_base_s: float = 2.0
    backoff_cap_s: float = 300.0
    jitter: float = 0.2


@dataclass(frozen=True)
class Lease:
    event_id: int
    record_id: uuid.UUID
    corpus_id: str
    version_seq: int
    reason: str
    event_type: str
    token: int
    attempts: int
    remaining_s: float  # lease time left at claim, by the database clock


def backoff_seconds(
    attempts: int,
    cfg: OutboxConfig,
    rng: Callable[[], float] = random.random,
) -> float:
    """Delay before attempt ``attempts + 1``: ``min(cap, base * 2**(attempts-1))``, jittered down.

    Jitter only shortens the delay (by up to ``jitter``), so the cap is a hard upper bound.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    raw = min(cfg.backoff_cap_s, cfg.backoff_base_s * (2 ** (attempts - 1)))
    return raw * (1.0 - cfg.jitter * rng())


_CLAIM = """
WITH exhausted AS (
    UPDATE index_outbox SET status='dead', terminal_reason='lease_expired_attempts_exhausted',
        lease_token=NULL, lease_expires_at=NULL, completed_at=now(), updated_at=now()
    WHERE status='leased' AND lease_expires_at <= now() AND attempts >= %(max)s
    RETURNING event_id
), c AS (
    SELECT o.event_id FROM index_outbox o
    WHERE ((o.status='pending' AND o.next_attempt_at <= now())
        OR (o.status='leased' AND o.lease_expires_at <= now() AND o.attempts < %(max)s))
      AND NOT EXISTS (SELECT 1 FROM index_outbox o2
                      WHERE o2.record_id = o.record_id AND o2.status='leased'
                        AND o2.lease_expires_at > now() AND o2.event_id <> o.event_id)
    ORDER BY o.event_id
    LIMIT %(n)s
    FOR UPDATE OF o SKIP LOCKED
)
UPDATE index_outbox o SET status='leased', attempts=o.attempts + 1, lease_owner=%(owner)s,
    lease_token=nextval('index_outbox_lease_seq'),
    lease_expires_at=now() + make_interval(secs => %(lease)s), claimed_at=now(), updated_at=now()
FROM c WHERE o.event_id = c.event_id
RETURNING o.event_id, o.record_id, o.corpus_id, o.version_seq, o.reason, o.event_type,
          o.lease_token, o.attempts,
          extract(epoch FROM (o.lease_expires_at - now()))::float8 AS remaining_s
"""

_FREE = (
    "status='pending', lease_token=NULL, lease_expires_at=NULL, updated_at=now(),"
    " next_attempt_at=now() + make_interval(secs => %s)"
)


class Outbox:
    def __init__(
        self, conn: psycopg.Connection[dict[str, Any]], owner: str, cfg: OutboxConfig | None = None
    ) -> None:
        self._conn = conn
        self.owner = owner
        self.cfg = cfg or OutboxConfig()

    # ------------------------------------------------------------------ producing
    def enqueue(
        self, record_id: uuid.UUID, corpus_id: str, version_seq: int, reason: str, event_type: str
    ) -> bool:
        """Idempotently (re)queue work for one record version.

        A live event (pending/leased) is left alone. A finished one (done/superseded/dead) is
        re-armed so repair can be requested again. Returns True if work is now pending.
        """
        if event_type not in EVENT_TYPES or reason not in {"backfill", "reconcile", "change"}:
            raise ValueError("unknown event type or reason")
        cur = self._conn.execute(
            "INSERT INTO index_outbox (record_id, corpus_id, version_seq, reason, event_type)"
            " VALUES (%s,%s,%s,%s,%s)"
            " ON CONFLICT (record_id, version_seq, reason) DO UPDATE SET status='pending',"
            " attempts=0, next_attempt_at=now(), lease_token=NULL, lease_expires_at=NULL,"
            " completed_at=NULL, terminal_reason=NULL, last_error_code=NULL, updated_at=now()"
            " WHERE index_outbox.status IN ('done','superseded','dead') RETURNING event_id",
            (record_id, corpus_id, version_seq, reason, event_type),
        )
        return cur.fetchone() is not None

    # ------------------------------------------------------------------ consuming
    def claim(self, n: int) -> list[Lease]:
        rows = self._conn.execute(
            _CLAIM,
            {
                "max": self.cfg.max_attempts,
                "n": n,
                "owner": self.owner,
                "lease": self.cfg.lease_seconds,
            },
        ).fetchall()
        return [
            Lease(r["event_id"], r["record_id"], r["corpus_id"], r["version_seq"], r["reason"],
                  r["event_type"], r["lease_token"], r["attempts"], r["remaining_s"])
            for r in rows
        ]  # fmt: skip

    def ack(
        self,
        lease: Lease,
        status: str,
        projected_version: int,
        index_name: str,
        reason: str | None = None,
    ) -> bool:
        """Acknowledge after a durable index write. All-or-nothing with the bookkeeping.

        Returns False (and changes nothing) if the lease was lost or expired.
        """
        if status not in {"done", "superseded"}:
            raise ValueError("ack status must be done or superseded")
        with self._conn.transaction():
            cur = self._conn.execute(
                "UPDATE index_outbox SET status=%s, completed_at=now(), terminal_reason=%s,"
                " last_error_code=NULL, lease_token=NULL, lease_expires_at=NULL, updated_at=now()"
                " WHERE event_id=%s AND status='leased' AND lease_token=%s"
                " AND lease_expires_at > now() RETURNING event_id",
                (status, reason if status == "superseded" else None, lease.event_id, lease.token),
            )
            if cur.fetchone() is None:
                return False
            self._conn.execute(
                "UPDATE records SET indexed_at=now(), indexed_version_seq=%s, indexed_index=%s"
                " WHERE record_id=%s AND (indexed_version_seq IS NULL OR indexed_version_seq <= %s)",
                (projected_version, index_name, lease.record_id, projected_version),
            )
            self._conn.execute(
                "UPDATE index_outbox SET status='superseded', completed_at=now(),"
                " terminal_reason=%s, updated_at=now()"
                " WHERE record_id=%s AND version_seq <= %s AND status='pending' AND event_id <> %s",
                (f"covered by projected version {projected_version}", lease.record_id,
                 projected_version, lease.event_id),
            )  # fmt: skip
        return True

    def retry(self, lease: Lease, error_code: str, delay_s: float) -> bool:
        cur = self._conn.execute(
            f"UPDATE index_outbox SET {_FREE}, last_error_code=%s"  # noqa: S608 - constant text
            " WHERE event_id=%s AND status='leased' AND lease_token=%s RETURNING event_id",
            (delay_s, error_code[:80], lease.event_id, lease.token),
        )
        return cur.fetchone() is not None

    def dead(self, lease: Lease, terminal_reason: str, error_code: str | None = None) -> bool:
        cur = self._conn.execute(
            "UPDATE index_outbox SET status='dead', terminal_reason=%s, last_error_code=%s,"
            " lease_token=NULL, lease_expires_at=NULL, completed_at=now(), updated_at=now()"
            " WHERE event_id=%s AND status='leased' AND lease_token=%s RETURNING event_id",
            (terminal_reason[:120], (error_code or "")[:80] or None, lease.event_id, lease.token),
        )
        return cur.fetchone() is not None

    def release(self, lease: Lease, *, count_attempt: bool = False) -> bool:
        """Give an unprocessed claim back immediately (graceful shutdown, generation operation)."""
        cur = self._conn.execute(
            f"UPDATE index_outbox SET {_FREE}, attempts=GREATEST(attempts - %s, 0)"  # noqa: S608
            " WHERE event_id=%s AND status='leased' AND lease_token=%s RETURNING event_id",
            (0.0, 0 if count_attempt else 1, lease.event_id, lease.token),
        )
        return cur.fetchone() is not None

    # ------------------------------------------------------------------ operator actions
    def requeue_dead(self, limit: int = 100, terminal_reason: str | None = None) -> int:
        """Explicit, bounded retry of dead letters (attempt counter reset)."""
        cur = self._conn.execute(
            "WITH d AS (SELECT event_id FROM index_outbox WHERE status='dead'"
            " AND (%s::text IS NULL OR terminal_reason = %s::text)"
            " ORDER BY event_id LIMIT %s FOR UPDATE SKIP LOCKED)"
            " UPDATE index_outbox o SET status='pending', attempts=0, next_attempt_at=now(),"
            " terminal_reason=NULL, last_error_code=NULL, completed_at=NULL, updated_at=now()"
            " FROM d WHERE o.event_id = d.event_id RETURNING o.event_id",
            (terminal_reason, terminal_reason, limit),
        )
        return len(cur.fetchall())

    def prune(self, older_than_days: float, limit: int = 1000) -> int:
        cur = self._conn.execute(
            "WITH d AS (SELECT event_id FROM index_outbox WHERE status IN ('done','superseded')"
            " AND completed_at < now() - make_interval(secs => %s) ORDER BY event_id LIMIT %s"
            " FOR UPDATE SKIP LOCKED) DELETE FROM index_outbox o USING d"
            " WHERE o.event_id = d.event_id RETURNING o.event_id",
            (older_than_days * 86400.0, limit),
        )
        return len(cur.fetchall())

    def stats(self) -> dict[str, Any]:
        """Bounded-cardinality operational numbers: states, ages, retries, lags. No record IDs."""
        c = self._conn
        by_status = {
            r["status"]: int(r["n"])
            for r in c.execute("SELECT status, count(*) AS n FROM index_outbox GROUP BY status")
        }
        for k in ("pending", "leased", "done", "superseded", "dead"):
            by_status.setdefault(k, 0)
        row = c.execute(
            "SELECT"
            " extract(epoch FROM now() - min(created_at) FILTER (WHERE status='pending'))::float8"
            "   AS oldest_pending_s,"
            " extract(epoch FROM now() - min(next_attempt_at) FILTER"
            "   (WHERE status='pending' AND next_attempt_at <= now()))::float8 AS oldest_due_s,"
            " count(*) FILTER (WHERE status='leased' AND lease_expires_at <= now()) AS expired_leases,"
            " count(*) FILTER (WHERE status IN ('pending','leased') AND attempts >= 1) AS retried_open,"
            " count(*) FILTER (WHERE status IN ('pending','leased') AND last_error_code IS NOT NULL)"
            "   AS with_errors,"
            " percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM completed_at - created_at))"
            "   FILTER (WHERE status='done' AND completed_at > now() - interval '1 hour') AS lag_p50_s,"
            " percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM completed_at - created_at))"
            "   FILTER (WHERE status='done' AND completed_at > now() - interval '1 hour') AS lag_p95_s,"
            " count(*) FILTER (WHERE status IN ('done','superseded')"
            "   AND completed_at > now() - interval '1 hour') AS completed_last_hour"
            " FROM index_outbox"
        ).fetchone()
        dead = {
            r["terminal_reason"]: int(r["n"])
            for r in c.execute(
                "SELECT terminal_reason, count(*) AS n FROM index_outbox WHERE status='dead'"
                " GROUP BY 1 ORDER BY 2 DESC LIMIT 10"
            )
        }
        proj = c.execute(
            "SELECT count(*) AS records,"
            " count(*) FILTER (WHERE indexed_version_seq = version_seq) AS projected_current,"
            " count(*) FILTER (WHERE indexed_version_seq IS NULL OR indexed_version_seq < version_seq)"
            "   AS not_projected FROM records"
        ).fetchone()
        assert row is not None and proj is not None
        return {
            "queue": by_status,
            "oldest_pending_age_s": row["oldest_pending_s"],
            "oldest_due_age_s": row["oldest_due_s"],
            "expired_leases": int(row["expired_leases"]),
            "open_events_with_attempts": int(row["retried_open"]),
            "open_events_with_errors": int(row["with_errors"]),
            "dead_letters_by_reason": dead,
            "completed_last_hour": int(row["completed_last_hour"]),
            "enqueue_to_ack_lag_s_last_hour": {"p50": row["lag_p50_s"], "p95": row["lag_p95_s"]},
            "projection": {k: int(v) for k, v in proj.items()},
        }
