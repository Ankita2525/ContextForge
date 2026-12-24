"""PostgreSQL authority store: version-ordered, idempotent record application.

Ordering rules for an incoming record against the stored one (see INVARIANTS I4/I5):

* same ``source_version``, same content hash      -> DUPLICATE (no change)
* same ``source_version``, different content hash -> CONFLICT (recorded, not applied)
* newer ``source_updated_at``                     -> accepted, ``version_seq`` + 1
* older ``source_updated_at``                     -> STALE (ignored; cannot revive/overwrite)
* different version but no usable timestamps      -> CONFLICT (cannot be ordered safely)

A tombstone is stored as a new version of the record, so an older upsert replayed
afterwards is STALE and cannot resurrect it.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from contextforge.domain import (
    RECORD_SCHEMA_VERSION,
    AccessModel,
    RecordDraft,
    SourceType,
    StoredRecord,
    Visibility,
    make_record_id,
)

CONNECT_TIMEOUT_S = 5
STATEMENT_TIMEOUT_MS = 15_000


UNCHECKED = -1  # save_sync_state: do not compare-and-swap (legacy/unserialised callers)


class CheckpointConflict(RuntimeError):
    """The sync checkpoint changed since it was read: another run won. Nothing was written."""


class SyncInProgress(RuntimeError):
    """Another process holds this source's sync lock."""


class ApplyOutcome(StrEnum):
    INSERTED = "inserted"
    UPDATED = "updated"
    DUPLICATE = "duplicate"
    STALE = "stale"
    CONFLICT = "conflict"
    TOMBSTONED = "tombstoned"


@dataclass(frozen=True)
class ApplyResult:
    outcome: ApplyOutcome
    record_id: uuid.UUID
    version_seq: int | None


@dataclass(frozen=True)
class EmbeddingRow:
    record_id: uuid.UUID
    model_key: str
    input_fingerprint: str
    record_version_seq: int
    content_hash: str
    dim: int
    vector: bytes
    token_count: int
    truncated: bool


@dataclass(frozen=True)
class SyncState:
    corpus_id: str
    source_key: str
    source_type: str
    checkpoint: dict[str, Any]
    last_attempt_at: datetime | None
    last_success_at: datetime | None
    last_status: str
    last_error: str | None
    last_run: dict[str, Any]
    revision: int = 0


def connect(dsn: str) -> psycopg.Connection[dict[str, Any]]:
    return psycopg.connect(
        dsn,
        row_factory=dict_row,
        autocommit=True,  # every write path uses an explicit `conn.transaction()` block
        connect_timeout=CONNECT_TIMEOUT_S,
        options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS}",
        application_name="contextforge",
    )


def _classify(
    existing: dict[str, Any], incoming: RecordDraft, incoming_hash: str
) -> ApplyOutcome | None:
    """Return a non-applying outcome, or None when the incoming record should be applied."""
    if existing["source_version"] == incoming.source_version:
        return (
            ApplyOutcome.DUPLICATE
            if existing["content_hash"] == incoming_hash
            else ApplyOutcome.CONFLICT
        )
    old_ts, new_ts = existing["source_updated_at"], incoming.source_updated_at
    if old_ts is None or new_ts is None:
        return ApplyOutcome.CONFLICT
    if new_ts < old_ts:
        return ApplyOutcome.STALE
    if new_ts == old_ts:
        return ApplyOutcome.CONFLICT
    return None


class RecordStore:
    """Short-lived unit of work around one connection. Not thread-safe; one per thread."""

    def __init__(self, conn: psycopg.Connection[dict[str, Any]]) -> None:
        self._conn = conn

    @property
    def conn(self) -> psycopg.Connection[dict[str, Any]]:
        return self._conn

    @classmethod
    @contextmanager
    def open(cls, dsn: str) -> Iterator[RecordStore]:
        with connect(dsn) as conn:
            yield cls(conn)

    # ------------------------------------------------------------------ record writes
    def apply(self, draft: RecordDraft) -> ApplyResult:
        record_id = draft.record_id
        incoming_hash = draft.content_hash()
        with self._conn.transaction():
            existing = self._lock(draft.corpus_id, draft.source_id)
            if existing is None:
                inserted = self._insert(draft, incoming_hash)
                if inserted:
                    # Same transaction as the record: both commit or neither does.
                    self._emit(record_id, draft.corpus_id, 1, "upsert")
                    return ApplyResult(ApplyOutcome.INSERTED, record_id, 1)
                # lost a concurrent-insert race
                existing = self._lock(draft.corpus_id, draft.source_id)
                assert existing is not None
            verdict = _classify(existing, draft, incoming_hash)
            if verdict is ApplyOutcome.CONFLICT:
                self._conn.execute(
                    "INSERT INTO record_conflicts (record_id, source_version, existing_hash,"
                    " incoming_hash) VALUES (%s, %s, %s, %s)",
                    (record_id, draft.source_version, existing["content_hash"], incoming_hash),
                )
            if verdict is not None:
                return ApplyResult(verdict, record_id, existing["version_seq"])
            seq = existing["version_seq"] + 1
            self._conn.execute(
                "UPDATE records SET source_url=%s, title=%s, content=%s, content_hash=%s,"
                " source_updated_at=%s, source_version=%s, version_seq=%s, tombstoned=false,"
                " tombstoned_at=NULL, visibility=%s, access_model=%s, acl_principals=%s,"
                " repository_license_spdx=%s, repository_license_url=%s, attribution=%s,"
                " extra=%s, schema_version=%s, updated_locally_at=now()"
                " WHERE record_id=%s AND corpus_id=%s",
                (
                    draft.source_url, draft.title, draft.content, incoming_hash,
                    draft.source_updated_at, draft.source_version, seq,
                    draft.visibility.value, draft.access_model.value, list(draft.acl_principals),
                    draft.repository_license_spdx, draft.repository_license_url,
                    draft.attribution, Jsonb(draft.extra), RECORD_SCHEMA_VERSION,
                    record_id, draft.corpus_id,
                ),
            )  # fmt: skip
            self._history(record_id, seq, draft.source_version, draft.source_updated_at,
                          incoming_hash, tombstone=False)  # fmt: skip
            access_changed = existing["visibility"] != draft.visibility.value or list(
                existing["acl_principals"]
            ) != list(draft.acl_principals)
            self._emit(
                record_id, draft.corpus_id, seq, "access_change" if access_changed else "upsert"
            )
            return ApplyResult(ApplyOutcome.UPDATED, record_id, seq)

    def tombstone(self, corpus_id: str, source_id: str, as_of: datetime) -> ApplyResult:
        """Record a deletion/visibility loss observed at ``as_of`` (must be timezone-aware).

        Scoped to ``corpus_id``: the same ``source_id`` in another corpus is never touched.

        Content is blanked. Replays of older upserts afterwards are STALE.
        """
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        record_id = make_record_id(corpus_id, source_id)
        version = f"tombstone@{as_of.astimezone(UTC).isoformat()}"
        with self._conn.transaction():
            existing = self._lock(corpus_id, source_id)
            if existing is None:
                raise KeyError(f"unknown record {source_id!r} in corpus {corpus_id!r}")
            if existing["tombstoned"] and existing["source_updated_at"] is not None \
                    and existing["source_updated_at"] >= as_of:  # fmt: skip
                return ApplyResult(ApplyOutcome.DUPLICATE, record_id, existing["version_seq"])
            if existing["source_updated_at"] is not None and as_of < existing["source_updated_at"]:
                return ApplyResult(ApplyOutcome.STALE, record_id, existing["version_seq"])
            seq = existing["version_seq"] + 1
            tomb_hash = _tombstone_hash(corpus_id, source_id, version)
            self._conn.execute(
                "UPDATE records SET title='', content='', content_hash=%s, source_updated_at=%s,"
                " source_version=%s, version_seq=%s, tombstoned=true, tombstoned_at=now(),"
                " updated_locally_at=now() WHERE record_id=%s AND corpus_id=%s",
                (tomb_hash, as_of, version, seq, record_id, corpus_id),
            )
            self._history(record_id, seq, version, as_of, tomb_hash, tombstone=True)
            self._emit(record_id, corpus_id, seq, "tombstone")
            return ApplyResult(ApplyOutcome.TOMBSTONED, record_id, seq)

    # ------------------------------------------------------------------ projection tracking
    def pending_projection(self, limit: int) -> list[StoredRecord]:
        rows = self._conn.execute(
            "SELECT * FROM records WHERE indexed_version_seq IS NULL"
            " OR indexed_version_seq < version_seq ORDER BY version_seq, record_id LIMIT %s",
            (limit,),
        ).fetchall()
        return [_to_stored(r) for r in rows]

    def mark_indexed(
        self, record_id: uuid.UUID, version_seq: int, index_name: str | None = None
    ) -> None:
        """Forward-only bookkeeping: never lowers ``indexed_version_seq`` (see set_projection)."""
        with self._conn.transaction():
            self._conn.execute(
                "UPDATE records SET indexed_at=now(),"
                " indexed_version_seq=GREATEST(COALESCE(indexed_version_seq, 0), %s),"
                " indexed_index=CASE WHEN COALESCE(indexed_version_seq, 0) <= %s"
                "   THEN COALESCE(%s, indexed_index) ELSE indexed_index END"
                " WHERE record_id=%s",
                (version_seq, version_seq, index_name, record_id),
            )

    def set_projection(
        self,
        record_id: uuid.UUID,
        version_seq: int | None,
        index_name: str | None = None,
        *,
        expect: int | object | None = UNCHECKED,
    ) -> bool:
        """Record what the *published* index really holds for this record (may lower the value).

        Used only by reconciliation. With ``expect`` it is a compare-and-set on the previously
        observed value, so a stale observation cannot overwrite bookkeeping a worker advanced
        meanwhile. Returns whether a row changed.
        """
        with self._conn.transaction():
            cur = self._conn.execute(
                "UPDATE records SET indexed_version_seq=%s::bigint,"
                " indexed_at=CASE WHEN %s::bigint IS NULL THEN NULL ELSE now() END,"
                " indexed_index=CASE WHEN %s::bigint IS NULL THEN NULL ELSE %s::text END"
                " WHERE record_id=%s"
                " AND (%s::boolean OR indexed_version_seq IS NOT DISTINCT FROM %s::bigint)",
                (version_seq, version_seq, version_seq, index_name, record_id,
                 expect is UNCHECKED, None if expect is UNCHECKED else expect),
            )  # fmt: skip
            return cur.rowcount > 0

    def get_by_id(self, record_id: uuid.UUID) -> StoredRecord | None:
        """Fresh, server-side read of the current authority state of one record."""
        row = self._conn.execute(
            "SELECT * FROM records WHERE record_id=%s", (record_id,)
        ).fetchone()
        return _to_stored(row) if row else None

    def page_records(self, after: uuid.UUID | None, limit: int) -> list[StoredRecord]:
        """Keyset-paged scan of every record (tombstones included), ordered by record_id."""
        rows = self._conn.execute(
            "SELECT * FROM records WHERE (%s::uuid IS NULL OR record_id > %s::uuid)"
            " ORDER BY record_id LIMIT %s",
            (after, after, limit),
        ).fetchall()
        return [_to_stored(r) for r in rows]

    # ------------------------------------------------------------------ embeddings (derived)
    def embedding_candidates(
        self, model_key: str, limit: int, source_type: str | None = None
    ) -> list[tuple[StoredRecord, EmbeddingRow | None]]:
        """Active records whose stored embedding is missing or was made for another version.

        The caller recomputes the input fingerprint: a stale *row* whose fingerprint still
        matches only needs its metadata refreshed, not a new model run.
        """
        rows = self._conn.execute(
            "SELECT r.*, e.model_key AS e_model_key, e.input_fingerprint AS e_fp,"
            " e.record_version_seq AS e_seq, e.content_hash AS e_hash, e.dim AS e_dim,"
            " e.vector AS e_vector, e.token_count AS e_tokens, e.truncated AS e_trunc"
            " FROM records r LEFT JOIN record_embeddings e"
            "   ON e.record_id = r.record_id AND e.model_key = %s"
            " WHERE NOT r.tombstoned AND (%s::text IS NULL OR r.source_type = %s::text)"
            "   AND (e.record_id IS NULL OR e.record_version_seq <> r.version_seq"
            "        OR e.content_hash <> r.content_hash)"
            " ORDER BY r.record_id LIMIT %s",
            (model_key, source_type, source_type, limit),
        ).fetchall()
        out: list[tuple[StoredRecord, EmbeddingRow | None]] = []
        for r in rows:
            emb = None
            if r["e_model_key"] is not None:
                emb = EmbeddingRow(
                    r["record_id"], r["e_model_key"], r["e_fp"], r["e_seq"], r["e_hash"],
                    r["e_dim"], bytes(r["e_vector"]), r["e_tokens"], r["e_trunc"],
                )  # fmt: skip
            out.append((_to_stored(r), emb))
        return out

    def save_embedding(self, row: EmbeddingRow) -> bool:
        """Version/hash-guarded cache write. Returns False if the row was *not* stored.

        Stored only if (1) the record is still at exactly ``record_version_seq`` with this
        ``content_hash`` in the authority, and (2) an existing row is not for a newer version.
        Both checks are one statement, so a slow worker that computed an old vector can never
        replace a current one, even if the two writes interleave arbitrarily.
        """
        with self._conn.transaction():
            cur = self._conn.execute(
                "INSERT INTO record_embeddings (record_id, model_key, input_fingerprint,"
                " record_version_seq, content_hash, dim, vector, token_count, truncated)"
                " SELECT r.record_id, %s, %s, r.version_seq, r.content_hash, %s, %s, %s, %s"
                " FROM records r WHERE r.record_id=%s AND r.version_seq=%s AND r.content_hash=%s"
                " ON CONFLICT (record_id, model_key) DO UPDATE SET"
                " input_fingerprint=EXCLUDED.input_fingerprint,"
                " record_version_seq=EXCLUDED.record_version_seq,"
                " content_hash=EXCLUDED.content_hash, dim=EXCLUDED.dim, vector=EXCLUDED.vector,"
                " token_count=EXCLUDED.token_count, truncated=EXCLUDED.truncated,"
                " embedded_at=now()"
                " WHERE record_embeddings.record_version_seq <= EXCLUDED.record_version_seq"
                " RETURNING record_id",
                (row.model_key, row.input_fingerprint, row.dim, row.vector, row.token_count,
                 row.truncated, row.record_id, row.record_version_seq, row.content_hash),
            )  # fmt: skip
            return cur.fetchone() is not None

    def embeddings_for(
        self, model_key: str, record_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, EmbeddingRow]:
        if not record_ids:
            return {}
        rows = self._conn.execute(
            "SELECT * FROM record_embeddings WHERE model_key=%s AND record_id = ANY(%s)",
            (model_key, record_ids),
        ).fetchall()
        return {
            r["record_id"]: EmbeddingRow(
                r["record_id"], r["model_key"], r["input_fingerprint"], r["record_version_seq"],
                r["content_hash"], r["dim"], bytes(r["vector"]), r["token_count"], r["truncated"],
            )
            for r in rows
        }  # fmt: skip

    def embedding_coverage(self, model_key: str) -> dict[str, int]:
        """Counts over *active* records: how many have a current embedding for ``model_key``."""
        row = self._conn.execute(
            "SELECT count(*) AS active,"
            " count(e.record_id) FILTER (WHERE e.record_version_seq = r.version_seq"
            "   AND e.content_hash = r.content_hash) AS current,"
            " count(e.record_id) FILTER (WHERE e.record_version_seq <> r.version_seq"
            "   OR e.content_hash <> r.content_hash) AS stale,"
            " count(*) FILTER (WHERE e.record_id IS NULL) AS missing,"
            " count(e.record_id) FILTER (WHERE e.truncated) AS truncated"
            " FROM records r LEFT JOIN record_embeddings e"
            "   ON e.record_id = r.record_id AND e.model_key = %s WHERE NOT r.tombstoned",
            (model_key,),
        ).fetchone()
        assert row is not None
        return {k: int(v) for k, v in row.items()}

    def get(self, corpus_id: str, source_id: str) -> StoredRecord | None:
        row = self._conn.execute(
            "SELECT * FROM records WHERE corpus_id=%s AND source_id=%s", (corpus_id, source_id)
        ).fetchone()
        return _to_stored(row) if row else None

    def all_for_source(self, corpus_id: str, source_key: str) -> list[StoredRecord]:
        rows = self._conn.execute(
            "SELECT * FROM records WHERE corpus_id=%s AND source_key=%s ORDER BY source_id",
            (corpus_id, source_key),
        ).fetchall()
        return [_to_stored(r) for r in rows]

    def counts(self) -> dict[str, int]:
        row = self._conn.execute(
            "SELECT count(*) AS total, count(*) FILTER (WHERE tombstoned) AS tombstoned,"
            " count(*) FILTER (WHERE indexed_version_seq IS NULL"
            "   OR indexed_version_seq < version_seq) AS pending_projection,"
            " (SELECT count(*) FROM record_conflicts) AS conflicts FROM records"
        ).fetchone()
        assert row is not None
        return {k: int(v) for k, v in row.items()}

    # ------------------------------------------------------------------ sync state
    def get_sync_state(self, corpus_id: str, source_key: str) -> SyncState | None:
        row = self._conn.execute(
            "SELECT * FROM sync_state WHERE corpus_id=%s AND source_key=%s",
            (corpus_id, source_key),
        ).fetchone()
        return _to_sync_state(row) if row else None

    def list_sync_states(self) -> list[SyncState]:
        rows = self._conn.execute(
            "SELECT * FROM sync_state ORDER BY corpus_id, source_key"
        ).fetchall()
        return [_to_sync_state(r) for r in rows]

    def save_sync_state(
        self,
        corpus_id: str,
        source_key: str,
        source_type: SourceType,
        *,
        status: str,
        checkpoint: dict[str, Any],
        run: dict[str, Any],
        error: str | None,
        success: bool,
        expected_revision: int | None = UNCHECKED,
    ) -> None:
        """Persist run state. With ``expected_revision`` it is a compare-and-swap.

        ``None`` means "no row may exist yet"; an integer is the revision that was read. If
        another run saved in between, ``CheckpointConflict`` is raised and nothing changes, so a
        slower/stale run can never regress a checkpoint.
        """
        args = (Jsonb(checkpoint), success, status, error, Jsonb(run))
        with self._conn.transaction():
            if expected_revision == UNCHECKED:
                self._conn.execute(
                    "INSERT INTO sync_state (corpus_id, source_key, source_type, checkpoint,"
                    " last_attempt_at, last_success_at, last_status, last_error, last_run,"
                    " updated_at, revision)"
                    " VALUES (%s, %s, %s, %s, now(), CASE WHEN %s THEN now() END, %s, %s, %s,"
                    " now(), 1)"
                    " ON CONFLICT (corpus_id, source_key) DO UPDATE SET"
                    " checkpoint=EXCLUDED.checkpoint, last_attempt_at=now(),"
                    " last_success_at=CASE WHEN %s THEN now() ELSE sync_state.last_success_at END,"
                    " last_status=EXCLUDED.last_status, last_error=EXCLUDED.last_error,"
                    " last_run=EXCLUDED.last_run, updated_at=now(),"
                    " revision=sync_state.revision + 1",
                    (corpus_id, source_key, source_type.value, args[0], success, status, error,
                     args[4], success),
                )  # fmt: skip
                return
            if expected_revision is None:
                cur = self._conn.execute(
                    "INSERT INTO sync_state (corpus_id, source_key, source_type, checkpoint,"
                    " last_attempt_at, last_success_at, last_status, last_error, last_run,"
                    " updated_at, revision)"
                    " VALUES (%s, %s, %s, %s, now(), CASE WHEN %s THEN now() END, %s, %s, %s,"
                    " now(), 1) ON CONFLICT DO NOTHING RETURNING revision",
                    (corpus_id, source_key, source_type.value, args[0], success, status, error,
                     args[4]),
                )  # fmt: skip
            else:
                cur = self._conn.execute(
                    "UPDATE sync_state SET checkpoint=%s, last_attempt_at=now(),"
                    " last_success_at=CASE WHEN %s THEN now() ELSE last_success_at END,"
                    " last_status=%s, last_error=%s, last_run=%s, updated_at=now(),"
                    " revision=revision + 1"
                    " WHERE corpus_id=%s AND source_key=%s AND revision=%s RETURNING revision",
                    (*args, corpus_id, source_key, expected_revision),
                )
            if cur.fetchone() is None:
                raise CheckpointConflict(
                    f"sync checkpoint for {source_key!r} changed since it was read; not saved"
                )

    @contextmanager
    def source_lock(self, corpus_id: str, source_key: str) -> Iterator[None]:
        """Exclusive, non-blocking, session-level lock serialising runs of one source."""
        key = f"sync:{corpus_id}:{source_key}"
        got = self._conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS ok", (key,)
        ).fetchone()
        if not got or not got["ok"]:
            raise SyncInProgress(f"another run is already syncing {source_key!r}")
        try:
            yield
        finally:
            self._conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (key,))

    # ------------------------------------------------------------------ internals
    def _lock(self, corpus_id: str, source_id: str) -> dict[str, Any] | None:
        return self._conn.execute(
            "SELECT * FROM records WHERE corpus_id=%s AND source_id=%s FOR UPDATE",
            (corpus_id, source_id),
        ).fetchone()

    def _insert(self, d: RecordDraft, content_hash: str) -> bool:
        cur = self._conn.execute(
            "INSERT INTO records (record_id, source_id, source_key, source_type, source_url, title,"
            " content, content_hash, source_updated_at, source_version, version_seq, corpus_id,"
            " visibility, access_model, acl_principals, repository_license_spdx,"
            " repository_license_url, attribution, extra, schema_version)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
            # Bare ON CONFLICT: a concurrent first insert may trip the (corpus, source) unique
            # index *or* the record_id primary key; both mean "someone else just created it".
            " ON CONFLICT DO NOTHING RETURNING record_id",
            (
                d.record_id, d.source_id, d.source_key, d.source_type.value, d.source_url, d.title,
                d.content, content_hash, d.source_updated_at, d.source_version, d.corpus_id,
                d.visibility.value, d.access_model.value, list(d.acl_principals),
                d.repository_license_spdx, d.repository_license_url, d.attribution,
                Jsonb(d.extra), RECORD_SCHEMA_VERSION,
            ),
        )  # fmt: skip
        if cur.fetchone() is None:
            return False
        self._history(d.record_id, 1, d.source_version, d.source_updated_at, content_hash,
                      tombstone=False)  # fmt: skip
        return True

    def _emit(
        self, record_id: uuid.UUID, corpus_id: str, version_seq: int, event_type: str
    ) -> None:
        """Insert the change event inside the caller's transaction (never its own)."""
        self._conn.execute(
            "INSERT INTO index_outbox (record_id, corpus_id, version_seq, reason, event_type)"
            " VALUES (%s, %s, %s, 'change', %s) ON CONFLICT DO NOTHING",
            (record_id, corpus_id, version_seq, event_type),
        )

    def _history(
        self,
        record_id: uuid.UUID,
        seq: int,
        source_version: str,
        source_updated_at: datetime | None,
        content_hash: str,
        *,
        tombstone: bool,
    ) -> None:
        self._conn.execute(
            "INSERT INTO record_versions (record_id, version_seq, source_version,"
            " source_updated_at, content_hash, tombstone) VALUES (%s,%s,%s,%s,%s,%s)",
            (record_id, seq, source_version, source_updated_at, content_hash, tombstone),
        )


def _tombstone_hash(corpus_id: str, source_id: str, version: str) -> str:
    blob = json.dumps(
        {"tombstone": True, "corpus_id": corpus_id, "source_id": source_id, "version": version}
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def _to_sync_state(row: dict[str, Any]) -> SyncState:
    return SyncState(
        corpus_id=row["corpus_id"],
        source_key=row["source_key"],
        source_type=row["source_type"],
        checkpoint=row["checkpoint"],
        last_attempt_at=row["last_attempt_at"],
        last_success_at=row["last_success_at"],
        last_status=row["last_status"],
        last_error=row["last_error"],
        last_run=row["last_run"],
        revision=row.get("revision", 0),
    )


def _to_stored(row: dict[str, Any]) -> StoredRecord:
    draft = RecordDraft(
        source_id=row["source_id"],
        source_key=row["source_key"],
        source_type=SourceType(row["source_type"]),
        source_url=row["source_url"],
        title=row["title"],
        content=row["content"],
        source_updated_at=row["source_updated_at"],
        source_version=row["source_version"],
        corpus_id=row["corpus_id"],
        visibility=Visibility(row["visibility"]),
        access_model=AccessModel(row["access_model"]),
        acl_principals=tuple(row["acl_principals"]),
        repository_license_spdx=row["repository_license_spdx"],
        repository_license_url=row["repository_license_url"],
        attribution=row["attribution"],
        extra=row["extra"],
    )
    return StoredRecord(
        record_id=row["record_id"],
        draft=draft,
        content_hash=row["content_hash"],
        version_seq=row["version_seq"],
        tombstoned=row["tombstoned"],
        ingested_at=row["ingested_at"],
        indexed_at=row["indexed_at"],
        indexed_version_seq=row["indexed_version_seq"],
        indexed_index=row.get("indexed_index"),
    )


def row_to_stored(row: dict[str, Any]) -> StoredRecord:
    """Public name of the row mapper (used by the read-only verification snapshot)."""
    return _to_stored(row)
