"""Fresh authority verification of retrieval candidates (the Phase 4 security gate).

OpenSearch is a *candidate index*. It may be stale, partially projected, or wrong. Nothing from
it is returned to a client until this module has re-read the authority and made the access
decision there. Two steps, deliberately separate:

1. **Candidate scope** (before searching): ``resolve_session`` turns a bearer token into a
   principal so the engine can prefilter. This is only a narrowing optimisation; it can be
   stale and is never relied upon for the decision.
2. **Verification snapshot** (after candidates are collected): ``verify`` opens ONE short
   ``REPEATABLE READ, READ ONLY`` PostgreSQL transaction and, inside that single snapshot,
   (a) re-resolves session validity, principal and *current* group memberships and (b) batch-
   reads every candidate record. Identity and records therefore come from the same instant: a
   revocation that committed before the snapshot is seen by both, one that commits after is
   seen by neither.

Precise semantics of ``verified_at``: it is ``clock_timestamp()`` evaluated by the FIRST
statement of the snapshot transaction, which is the statement that establishes the snapshot.
Every transaction that committed before that statement began is visible; none that commits
afterwards is. ``verified_at`` therefore lags the snapshot by at most the (sub-millisecond)
execution time of that one statement. The result may become wrong the instant the snapshot
ends (revocation commits after verification, before the response is delivered): that window is
inherent, bounded by this function's latency plus response assembly, and is not closed.

Public profile (``AuthorityGate(profile="public")``): inside the SAME snapshot the profile guard
(lock, database identity, constraints, triggers, digest) is re-checked, and every candidate
record must satisfy the public-eligibility predicate (allowlisted source, pinned provenance,
reviewed rights, public visibility, no ACL) before it can become an accepted result, a snippet,
a ranking input, a page or evidence. A failed guard fails the whole request closed (503, generic);
an ineligible record is suppressed exactly like a stale or unauthorized one (no oracle). This is
policy enforcement against drift and bugs, not resistance to a malicious database superuser.

Fail closed: any database error, timeout, or exhausted deadline raises ``AuthorityUnavailable``.
There is no lexical or "unverified" fallback. Unknown/expired/revoked tokens and principals that
no longer belong to the requested tenant all raise the same ``Unauthenticated``.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

import psycopg
from psycopg.rows import dict_row

from contextforge.access.authority import AccessAuthority
from contextforge.access.policy import Principal, is_authorized
from contextforge.access.scope import SearchScope
from contextforge.access.tokens import hash_token
from contextforge.db.store import row_to_stored
from contextforge.domain import StoredRecord
from contextforge.profile import is_public_eligible, verify_public_guard
from contextforge.search.backend import SearchHit

log = logging.getLogger("contextforge.verify")

MAX_VERIFY_BATCH = 1000


class AuthorityUnavailable(RuntimeError):
    """Verification could not be completed: the request must fail closed (no results)."""

    log_safe = True  # always raised with a fixed message; the cause is never chained into it


class Unauthenticated(RuntimeError):
    """No valid session for the requested scope. One class for every cause (no oracle)."""

    log_safe = True


@dataclass(frozen=True)
class Snapshot:
    verified_at: dt.datetime  # database clock inside the snapshot (see module docstring)
    principal: Principal | None
    # record_id -> authority record for every UNIQUE candidate ID whose record exists, is active
    # and is authorized for this viewer. This says nothing about whether a given index *claim*
    # about it is current: use ``claim_ok`` per occurrence (a hybrid query can carry two
    # different claims for one ID, e.g. a stale lexical hit and a current vector hit).
    records: dict[str, StoredRecord]
    # record_id -> record, only for IDs with at least one occurrence whose claims match the
    # authority (version, hash, source id, corpus).
    accepted: dict[str, StoredRecord]
    suppressed: int  # internal only (logs/metrics); NEVER placed in a response
    scope: SearchScope | None = None

    def claim_ok(self, hit: SearchHit) -> bool:
        """Does THIS occurrence's identity/version/hash claim equal the verified authority row?"""
        rec = self.records.get(hit.record_id)
        return (
            rec is not None
            and self.scope is not None
            and record_matches_candidate(rec, hit, self.scope)
        )


class Authority(Protocol):
    """What the online path needs from the authority (the real gate, or a labelled test fake)."""

    def resolve_session(self, token: str) -> Principal: ...
    def verify(
        self, scope: SearchScope, token: str | None, candidates: Iterable[SearchHit]
    ) -> Snapshot: ...


class UnavailableAuthority:
    """Used when no authority database is configured: every request fails closed."""

    def resolve_session(self, token: str) -> Principal:
        raise AuthorityUnavailable("authority not configured")

    def verify(
        self, scope: SearchScope, token: str | None, candidates: Iterable[SearchHit]
    ) -> Snapshot:
        raise AuthorityUnavailable("authority not configured")


class AuthorityGate:
    """Opens verification snapshots against PostgreSQL. Thread-safe: one connection per call.

    ``fault`` is a test-only hook ``fault(point)`` called at named points
    (``"before_snapshot"``, ``"after_snapshot"``, ``"before_commit"``); production leaves it
    ``None``. Tests use it to commit authority changes at exact moments (barriers, not sleeps).
    """

    def __init__(
        self,
        dsn: str,
        timeout_ms: int = 2000,
        fault: Callable[[str], None] | None = None,
        profile: str = "dev",
    ) -> None:
        if profile not in {"dev", "public"}:
            raise ValueError("profile must be 'dev' or 'public'")
        self._dsn = dsn
        self._timeout_ms = timeout_ms
        self._profile = profile
        self.fault = fault

    # ------------------------------------------------------------------ plumbing
    def _connect(self) -> psycopg.Connection[dict[str, Any]]:
        return psycopg.connect(
            self._dsn,
            row_factory=dict_row,
            autocommit=True,
            connect_timeout=max(1, self._timeout_ms // 1000),
            application_name="contextforge-verify",
        )

    def _hook(self, point: str) -> None:
        if self.fault is not None:
            self.fault(point)

    # ------------------------------------------------------------------ step 1
    def resolve_session(self, token: str) -> Principal:
        """Candidate-scope step: resolve a bearer token to a principal (may be stale by verify)."""
        try:
            with self._connect() as conn:
                conn.execute(f"SET statement_timeout = {int(self._timeout_ms)}")
                p = AccessAuthority(conn).resolve_token(hash_token(token))
        except psycopg.Error:
            log.warning("session resolution failed", exc_info=True)
            raise AuthorityUnavailable("authority unavailable") from None
        if p is None:
            raise Unauthenticated("no valid session")
        return p

    # ------------------------------------------------------------------ step 2
    def verify(
        self, scope: SearchScope, token: str | None, candidates: Iterable[SearchHit]
    ) -> Snapshot:
        """Verify ``candidates`` against ONE fresh consistent snapshot. See module docstring."""
        started = time.monotonic()
        deadline = started + self._timeout_ms / 1000
        hits = list(candidates)
        self._hook("before_snapshot")
        if len(hits) > MAX_VERIFY_BATCH:  # total occurrences across arms (2 x depth <= 1000)
            raise AuthorityUnavailable("too many candidates to verify")  # programming error
        if scope.tenant_scoped and token is None:
            raise Unauthenticated("no valid session")
        try:
            with self._connect() as conn, conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                conn.execute(f"SET LOCAL statement_timeout = {int(self._timeout_ms)}")
                conn.execute(f"SET LOCAL lock_timeout = {int(self._timeout_ms)}")
                # The first real statement establishes the snapshot and reads its timestamp.
                row = conn.execute("SELECT clock_timestamp() AS at").fetchone()
                assert row is not None
                verified_at: dt.datetime = row["at"]
                self._hook("after_snapshot")
                if self._profile == "public":
                    guard = verify_public_guard(conn)
                    if guard:  # a known profile failure is never served as healthy
                        log.error("public profile guard failed", extra={"problems": guard})
                        raise AuthorityUnavailable("authority unavailable")
                principal: Principal | None = None
                if scope.tenant_scoped:
                    assert token is not None
                    principal = AccessAuthority(conn).resolve_token(hash_token(token), verified_at)
                    if principal is None or principal.tenant_id != scope.corpus_id:
                        raise Unauthenticated("no valid session")
                ids = _record_uuids(hits)
                records: dict[str, StoredRecord] = {}
                if ids:
                    rows = conn.execute(
                        "SELECT * FROM records WHERE corpus_id = %s AND record_id = ANY(%s)",
                        (scope.corpus_id, ids),
                    ).fetchall()
                    records = {str(r["record_id"]): row_to_stored(r) for r in rows}
                    if self._profile == "public":  # policy BEFORE anything else sees a record
                        records = {k: r for k, r in records.items() if is_public_eligible(r)}
                self._hook("before_commit")
        except psycopg.Error:
            log.warning("authority verification failed", exc_info=True)
            raise AuthorityUnavailable("authority unavailable") from None
        if time.monotonic() > deadline:
            raise AuthorityUnavailable("verification deadline exceeded")
        # ONE batched read (unique IDs), then a per-OCCURRENCE comparison: every distinct claim
        # (arm) is checked against the same snapshot row, so a stale claim never rides on a
        # current one, and never suppresses it.
        authorized = {rid: r for rid, r in records.items() if is_authorized(r, principal)}
        accepted: dict[str, StoredRecord] = {}
        for h in hits:
            rec = authorized.get(h.record_id)
            if rec is not None and record_matches_candidate(rec, h, scope):
                accepted[h.record_id] = rec
        suppressed = len({h.record_id for h in hits}) - len(accepted)
        return Snapshot(verified_at, principal, authorized, accepted, suppressed, scope)


def _record_uuids(hits: Iterable[SearchHit]) -> list[uuid.UUID]:
    out: dict[uuid.UUID, None] = {}
    for h in hits:
        try:
            out.setdefault(uuid.UUID(h.record_id))
        except ValueError:
            continue  # a malformed candidate ID simply cannot be verified -> suppressed
    return list(out)


def record_matches_candidate(rec: StoredRecord, hit: SearchHit, scope: SearchScope) -> bool:
    """The index's claims about this candidate must equal the authority's current facts."""
    return (
        not rec.tombstoned
        and str(rec.record_id) == hit.record_id
        and rec.draft.corpus_id == scope.corpus_id
        and rec.draft.source_id == hit.source_id
        and rec.version_seq == hit.version_seq
        and rec.content_hash == hit.content_hash
    )
