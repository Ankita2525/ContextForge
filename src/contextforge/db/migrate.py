"""Minimal forward/backward SQL migration runner with checksum drift detection."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from importlib import resources
from typing import Any

import psycopg
from psycopg.rows import tuple_row

ADVISORY_LOCK_KEY = 7_262_201  # arbitrary constant: serializes concurrent migrators
FILE_RE = re.compile(r"^(?P<version>\d{4})_(?P<name>[a-z0-9_]+)\.(?P<dir>up|down)\.sql$")


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up_sql: str
    down_sql: str | None

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.up_sql.encode()).hexdigest()


def load_migrations() -> list[Migration]:
    ups: dict[int, tuple[str, str]] = {}
    downs: dict[int, str] = {}
    for entry in resources.files("contextforge.db").joinpath("migrations").iterdir():
        m = FILE_RE.match(entry.name)
        if not m:
            continue
        version = int(m["version"])
        text = entry.read_text(encoding="utf-8")
        if m["dir"] == "up":
            ups[version] = (m["name"], text)
        else:
            downs[version] = text
    migrations = [Migration(v, n, sql, downs.get(v)) for v, (n, sql) in sorted(ups.items())]
    if [m.version for m in migrations] != list(range(1, len(migrations) + 1)):
        raise MigrationError("migration versions must be contiguous starting at 1")
    return migrations


def _ensure_table(conn: psycopg.Connection[Any]) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version integer PRIMARY KEY, name text NOT NULL, checksum text NOT NULL,"
        " applied_at timestamptz NOT NULL DEFAULT now())"
    )


def applied_versions(conn: psycopg.Connection[Any]) -> dict[int, str]:
    _ensure_table(conn)
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("SELECT version, checksum FROM schema_migrations")
        return {int(v): str(c) for v, c in cur.fetchall()}


def migrate_up(conn: psycopg.Connection[Any]) -> list[int]:
    """Apply all pending migrations. Returns the versions applied in this call."""
    migrations = load_migrations()
    newly: list[int] = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK_KEY,))
        done = applied_versions(conn)
        for m in migrations:
            if m.version in done:
                if done[m.version] != m.checksum:
                    raise MigrationError(
                        f"migration {m.version:04d}_{m.name} was modified after being applied"
                    )
                continue
            conn.execute(m.up_sql.encode())
            conn.execute(
                "INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                (m.version, m.name, m.checksum),
            )
            newly.append(m.version)
    return newly


def migrate_down_latest(conn: psycopg.Connection[Any]) -> int:
    """Roll back the most recently applied migration. Destructive; returns its version."""
    migrations = {m.version: m for m in load_migrations()}
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK_KEY,))
        done = applied_versions(conn)
        if not done:
            raise MigrationError("nothing to roll back")
        latest = max(done)
        m = migrations.get(latest)
        if m is None or m.down_sql is None:
            raise MigrationError(f"no down migration available for version {latest}")
        conn.execute(m.down_sql.encode())
        conn.execute("DELETE FROM schema_migrations WHERE version = %s", (latest,))
    return latest
