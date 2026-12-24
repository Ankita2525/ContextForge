"""Authority-side access control data: tenants, principals, groups, memberships, sessions.

Everything here runs against PostgreSQL and is the *only* source of truth for identity and
membership. Changes are durable rows; the next verification snapshot sees them, no reindexing.
Operator-only: nothing in this module is reachable from an HTTP route.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg

from contextforge.access.policy import Principal
from contextforge.access.tokens import MAX_TTL_SECONDS, hash_token, new_token

MAX_GROUPS_PER_PRINCIPAL = 50  # keeps the candidate-time ACL filter within MAX_ACL_PRINCIPALS


class AccessError(RuntimeError):
    """An operator-side access-control change was refused (message is safe to print)."""


@dataclass(frozen=True)
class IssuedSession:
    session_id: uuid.UUID
    token: str  # plaintext, returned ONCE to the issuing operator; never stored or logged
    expires_at: dt.datetime


Conn = psycopg.Connection[dict[str, Any]]


class AccessAuthority:
    def __init__(self, conn: Conn) -> None:
        self._c = conn

    # ------------------------------------------------------------------ directory (idempotent)
    def ensure_tenant(self, tenant_id: str, display_name: str) -> None:
        self._c.execute(
            "INSERT INTO tenants (tenant_id, display_name) VALUES (%s, %s)"
            " ON CONFLICT (tenant_id) DO NOTHING",
            (tenant_id, display_name),
        )

    def ensure_principal(self, tenant_id: str, principal_id: str, display_name: str) -> None:
        self._c.execute(
            "INSERT INTO principals (tenant_id, principal_id, display_name) VALUES (%s, %s, %s)"
            " ON CONFLICT (tenant_id, principal_id) DO NOTHING",
            (tenant_id, principal_id, display_name),
        )

    def ensure_group(self, tenant_id: str, group_id: str, display_name: str) -> None:
        self._c.execute(
            "INSERT INTO groups (tenant_id, group_id, display_name) VALUES (%s, %s, %s)"
            " ON CONFLICT (tenant_id, group_id) DO NOTHING",
            (tenant_id, group_id, display_name),
        )

    def set_principal_active(self, tenant_id: str, principal_id: str, active: bool) -> None:
        cur = self._c.execute(
            "UPDATE principals SET active=%s WHERE tenant_id=%s AND principal_id=%s",
            (active, tenant_id, principal_id),
        )
        if cur.rowcount == 0:
            raise AccessError("unknown principal")
        self._audit(
            "principal_active" if active else "principal_deactivated", tenant_id, principal_id
        )

    def add_member(self, tenant_id: str, group_id: str, principal_id: str) -> bool:
        """Add a current membership. Idempotent; True if a new membership was created."""
        with self._c.transaction():
            n = self._c.execute(
                "SELECT count(*) AS n FROM group_members WHERE tenant_id=%s AND principal_id=%s"
                " AND revoked_at IS NULL",
                (tenant_id, principal_id),
            ).fetchone()
            if n and n["n"] >= MAX_GROUPS_PER_PRINCIPAL:
                raise AccessError("too many group memberships for one principal")
            cur = self._c.execute(
                "INSERT INTO group_members (tenant_id, group_id, principal_id) VALUES (%s,%s,%s)"
                " ON CONFLICT DO NOTHING",
                (tenant_id, group_id, principal_id),
            )
            if cur.rowcount:
                self._audit("member_added", tenant_id, principal_id, group_id)
            return bool(cur.rowcount)

    def remove_member(self, tenant_id: str, group_id: str, principal_id: str) -> bool:
        """End the current membership (history is kept). True if one was current."""
        with self._c.transaction():
            cur = self._c.execute(
                "UPDATE group_members SET revoked_at=now() WHERE tenant_id=%s AND group_id=%s"
                " AND principal_id=%s AND revoked_at IS NULL",
                (tenant_id, group_id, principal_id),
            )
            if cur.rowcount:
                self._audit("member_removed", tenant_id, principal_id, group_id)
            return bool(cur.rowcount)

    # ------------------------------------------------------------------ sessions
    def issue_session(
        self, tenant_id: str, principal_id: str, ttl_seconds: int, label: str | None = None
    ) -> IssuedSession:
        if not 60 <= ttl_seconds <= MAX_TTL_SECONDS:
            raise AccessError(f"ttl must be between 60 and {MAX_TTL_SECONDS} seconds")
        token = new_token()
        with self._c.transaction():
            ok = self._c.execute(
                "SELECT 1 FROM principals WHERE tenant_id=%s AND principal_id=%s AND active",
                (tenant_id, principal_id),
            ).fetchone()
            if ok is None:
                raise AccessError("unknown or inactive principal")
            row = self._c.execute(
                "INSERT INTO sessions (token_hash, tenant_id, principal_id, expires_at, label)"
                " VALUES (%s,%s,%s, now() + make_interval(secs => %s), %s)"
                " RETURNING session_id, expires_at",
                (hash_token(token), tenant_id, principal_id, ttl_seconds, label),
            ).fetchone()
            assert row is not None
            self._audit("session_issued", tenant_id, principal_id, str(row["session_id"]))
        return IssuedSession(row["session_id"], token, row["expires_at"])

    def revoke_session(self, session_id: uuid.UUID) -> bool:
        cur = self._c.execute(
            "UPDATE sessions SET revoked_at=now() WHERE session_id=%s AND revoked_at IS NULL"
            " RETURNING tenant_id, principal_id",
            (session_id,),
        )
        row = cur.fetchone()
        if row:
            self._audit("session_revoked", row["tenant_id"], row["principal_id"], str(session_id))
        return row is not None

    def revoke_principal_sessions(self, tenant_id: str, principal_id: str) -> int:
        cur = self._c.execute(
            "UPDATE sessions SET revoked_at=now() WHERE tenant_id=%s AND principal_id=%s"
            " AND revoked_at IS NULL RETURNING session_id",
            (tenant_id, principal_id),
        )
        n = len(cur.fetchall())
        if n:
            self._audit("sessions_revoked", tenant_id, principal_id, f"{n} sessions")
        return n

    def list_sessions(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        """Operator listing. Never includes tokens or hashes."""
        return self._c.execute(
            "SELECT session_id, tenant_id, principal_id, issued_at, expires_at, revoked_at, label"
            " FROM sessions WHERE (%s::text IS NULL OR tenant_id=%s::text) ORDER BY issued_at",
            (tenant_id, tenant_id),
        ).fetchall()

    # ------------------------------------------------------------------ resolution
    def resolve_token(self, token_hash: str, at: dt.datetime | None = None) -> Principal | None:
        """Resolve a session to a principal using THIS connection's current view of the data.

        Valid means: the session exists, is not revoked, has not expired at ``at`` (default: the
        database clock), and its principal is active. Returns None for every failure alike, so
        callers cannot distinguish unknown, expired, revoked and deactivated.
        """
        row = self._c.execute(
            "SELECT s.session_id, s.tenant_id, s.principal_id FROM sessions s"
            " JOIN principals p ON p.tenant_id=s.tenant_id AND p.principal_id=s.principal_id"
            " WHERE s.token_hash=%s AND s.revoked_at IS NULL"
            "   AND s.expires_at > COALESCE(%s::timestamptz, clock_timestamp()) AND p.active",
            (token_hash, at),
        ).fetchone()
        if row is None:
            return None
        groups = self._c.execute(
            "SELECT group_id FROM group_members WHERE tenant_id=%s AND principal_id=%s"
            " AND revoked_at IS NULL ORDER BY group_id",
            (row["tenant_id"], row["principal_id"]),
        ).fetchall()
        return Principal(
            row["tenant_id"], row["principal_id"], tuple(g["group_id"] for g in groups),
            row["session_id"],
        )  # fmt: skip

    def _audit(
        self, action: str, tenant: str | None, principal: str | None, detail: str | None = None
    ) -> None:
        self._c.execute(
            "INSERT INTO access_audit (actor, action, tenant_id, principal_id, detail)"
            " VALUES ('operator-cli', %s, %s, %s, %s)",
            (action, tenant, principal, detail),
        )
