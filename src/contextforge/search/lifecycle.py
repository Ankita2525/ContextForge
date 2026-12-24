"""Index generations: build -> validate -> publish (alias swap) -> rollback, with reconciliation.

The index is a *derived* projection of PostgreSQL. A schema change is therefore a rebuild into a
new physical index (``<alias>-v<N>``) while the alias keeps serving the old one:

1. ``build``    create the new index *without* the alias, project every record (and, for v3, its
                current verified embedding) from PostgreSQL. Writes are externally versioned by
                ``version_seq``, so re-running is idempotent. PostgreSQL's projection state
                (``indexed_version_seq``) is not touched while building.
2. ``validate`` compare the new index with PostgreSQL record by record: same ID set, same
                ``version_seq`` and ``content_hash``, same tombstone flag, and (when vectors are
                required) a vector from the expected model for every active record.
3. ``publish``  only if validation passed: swap the alias in ONE atomic ``_aliases`` call, then
                reconcile PostgreSQL's projection state with what the published index holds.
4. ``rollback`` swap the alias back to the previous physical index (kept untouched), after
                verifying it still matches its own mapping, then reconcile again.

Nothing here deletes an index or any data. The old physical index stays until an operator removes
it deliberately.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from opensearchpy import OpenSearch, helpers

from contextforge.db.store import RecordStore
from contextforge.domain import StoredRecord
from contextforge.retrieval.embeddings import (
    EmbeddingError,
    input_fingerprint,
    passage_text,
    unpack_vector,
    validate_vector,
)
from contextforge.search.backend import BackendError, VectorPayload
from contextforge.search.opensearch_backend import OpenSearchBackend

log = logging.getLogger("contextforge.index")
PAGE = 200


class PublishRefused(BackendError):
    """Validation did not pass; the alias was not touched."""


class GenerationBusy(BackendError):
    """Index workers are mid-write (or another generation operation runs): try again shortly."""


# Session-level PostgreSQL advisory lock that serialises *alias/generation operations* against the
# worker's index writes. Workers take it SHARED for the instant of one write+ack (never across
# embedding inference); validate -> publish -> reconcile takes it EXCLUSIVE. It is explicit
# serialisation, not an atomic transaction across PostgreSQL and OpenSearch: an event enqueued
# while the lock is held simply waits in the outbox and is projected into whichever generation is
# serving afterwards, and ``reconcile`` verifies the result.
GENERATION_LOCK_KEY = 7_262_203


def try_shared_generation_lock(conn: Any) -> bool:
    row = conn.execute(
        "SELECT pg_try_advisory_lock_shared(%s) AS ok", (GENERATION_LOCK_KEY,)
    ).fetchone()
    return bool(row and row["ok"])


def release_shared_generation_lock(conn: Any) -> None:
    conn.execute("SELECT pg_advisory_unlock_shared(%s)", (GENERATION_LOCK_KEY,))


@contextmanager
def generation_exclusive(
    conn: Any,
    wait_s: float = 30.0,
    poll_s: float = 0.2,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[None]:
    deadline = time.monotonic() + wait_s
    while True:
        row = conn.execute(
            "SELECT pg_try_advisory_lock(%s) AS ok", (GENERATION_LOCK_KEY,)
        ).fetchone()
        if row and row["ok"]:
            break
        if time.monotonic() >= deadline:
            raise GenerationBusy("index writers or another generation operation hold the lock")
        sleep(poll_s)
    try:
        yield
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (GENERATION_LOCK_KEY,))


def load_vector_payloads(
    store: RecordStore, records: list[StoredRecord], model_key: str | None
) -> tuple[dict[Any, VectorPayload], int]:
    """Current, fingerprint-verified vectors for ``records``; plus how many had none.

    A stored vector is used only if it was made for this exact record version and text under the
    same model key; anything else is treated as missing (never mixed in).
    """
    if model_key is None:
        return {}, 0
    active = [r for r in records if not r.tombstoned]
    rows = store.embeddings_for(model_key, [r.record_id for r in active])
    out: dict[Any, VectorPayload] = {}
    missing = 0
    for r in active:
        row = rows.get(r.record_id)
        fp = input_fingerprint(model_key, passage_text(r.draft.title, r.draft.content))
        if (
            row is None
            or row.record_version_seq != r.version_seq
            or row.content_hash != r.content_hash
            or row.input_fingerprint != fp
        ):
            missing += 1
            continue
        try:
            vec = validate_vector(unpack_vector(row.vector, row.dim), row.dim)
        except EmbeddingError:
            missing += 1
            continue
        out[r.record_id] = VectorPayload(model_key, fp, tuple(float(x) for x in vec))
    return out, missing


@dataclass
class BuildReport:
    index_name: str
    created: bool
    records: int = 0
    outcomes: dict[str, int] = field(default_factory=dict)
    without_vector: int = 0


def build_generation(
    store: RecordStore, backend: OpenSearchBackend, *, require_vectors: bool = False
) -> BuildReport:
    """Project every PostgreSQL record into ``backend``'s physical index (alias untouched)."""
    created = backend.create_generation()
    report = BuildReport(backend.index_name, created)
    outcomes: Counter[str] = Counter()
    after = None
    while True:
        page = store.page_records(after, PAGE)
        if not page:
            break
        payloads, missing = (
            load_vector_payloads(store, page, backend.model_key)
            if backend.supports_vectors
            else ({}, 0)
        )
        report.without_vector += missing
        if require_vectors and missing:
            raise BackendError(
                f"{missing} active records have no current embedding; run `contextforge embed run`"
            )
        for res in backend.index_records(page, payloads):
            outcomes[res.outcome.value] += 1
        report.records += len(page)
        after = page[-1].record_id
    backend.refresh()
    report.outcomes = dict(outcomes)
    return report


@dataclass
class ValidationReport:
    index_name: str
    pg_records: int = 0
    index_docs: int = 0
    missing_in_index: int = 0
    unexpected_in_index: int = 0
    version_mismatch: int = 0
    hash_mismatch: int = 0
    tombstone_mismatch: int = 0
    engine_version_mismatch: int = 0
    out_of_scope_docs: int = 0
    vectors_required: bool = False
    active_records: int = 0
    vectors_present: int = 0
    vectors_missing: int = 0
    vector_field_docs: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _scan(client: OpenSearch, index: str) -> Iterator[dict[str, Any]]:
    yield from helpers.scan(
        client,
        index=index,
        query={
            "query": {"match_all": {}},
            "version": True,  # include the engine's external _version in every hit
            "_source": {"excludes": ["embedding", "content", "title"]},
        },
        size=500,
        preserve_order=False,
    )


def validate_generation(
    store: RecordStore, backend: OpenSearchBackend, *, require_vectors: bool
) -> ValidationReport:
    """Read-only. Compares the physical index with PostgreSQL; ``ok`` only if they agree."""
    client = backend.client
    client.indices.refresh(index=backend.index_name)
    rep = ValidationReport(backend.index_name, vectors_required=require_vectors)
    docs: dict[str, dict[str, Any]] = {}
    for hit in _scan(client, backend.index_name):
        src = hit["_source"]
        docs[str(hit["_id"])] = {
            "seq": src.get("version_seq"),
            "hash": src.get("content_hash"),
            "tomb": src.get("tombstoned"),
            "model": src.get("embedding_model"),
            "engine_version": hit.get("_version"),
            "corpus": src.get("corpus_id"),
            "visibility": src.get("visibility"),
            "acl": src.get("acl_principals"),
        }
    rep.index_docs = len(docs)
    seen: set[str] = set()
    after = None
    while True:
        page = store.page_records(after, PAGE)
        if not page:
            break
        after = page[-1].record_id
        for r in page:
            rep.pg_records += 1
            rid = str(r.record_id)
            seen.add(rid)
            d = docs.get(rid)
            if not r.tombstoned:
                rep.active_records += 1
            if d is None:
                rep.missing_in_index += 1
                continue
            if d["seq"] != r.version_seq:
                rep.version_mismatch += 1
            if d["hash"] != r.content_hash:
                rep.hash_mismatch += 1
            if d["tomb"] != r.tombstoned:
                rep.tombstone_mismatch += 1
            if d["engine_version"] != r.version_seq:  # the external version the engine enforces
                rep.engine_version_mismatch += 1
            if (
                d["corpus"] != r.draft.corpus_id
                or d["visibility"] != r.draft.visibility.value
                or list(d["acl"] or []) != list(r.draft.acl_principals)
            ):
                rep.out_of_scope_docs += 1
            if not r.tombstoned:
                if d["model"] is not None and d["model"] == backend.model_key:
                    rep.vectors_present += 1
                else:
                    rep.vectors_missing += 1
    rep.unexpected_in_index = len(set(docs) - seen)
    if backend.supports_vectors:
        rep.vector_field_docs = int(
            client.count(
                index=backend.index_name, body={"query": {"exists": {"field": "embedding"}}}
            )["count"]
        )
        if rep.vector_field_docs != sum(1 for d in docs.values() if d["model"] is not None):
            rep.problems.append("documents claiming a vector and documents with a vector differ")
    checks = [
        (rep.missing_in_index, "records missing from the index"),
        (rep.unexpected_in_index, "documents in the index that are not in PostgreSQL"),
        (rep.version_mismatch, "version_seq mismatches"),
        (rep.hash_mismatch, "content_hash mismatches"),
        (rep.tombstone_mismatch, "tombstone mismatches"),
        (rep.engine_version_mismatch, "engine external-version mismatches"),
        (rep.out_of_scope_docs, "documents whose corpus/visibility/ACL differ from PostgreSQL"),
    ]
    rep.problems += [f"{n} {msg}" for n, msg in checks if n]
    if require_vectors and rep.vectors_missing:
        rep.problems.append(f"{rep.vectors_missing} active records have no vector in the index")
    return rep


def alias_targets(client: OpenSearch, alias: str) -> list[str]:
    try:
        return sorted(client.indices.get_alias(name=alias))
    except Exception as exc:  # NotFoundError when the alias does not exist yet
        if getattr(exc, "status_code", None) == 404:
            return []
        raise


def publish_generation(
    backend: OpenSearchBackend, report: ValidationReport
) -> dict[str, list[str]]:
    """Atomically point the alias at ``backend``'s index. Refuses unless ``report.ok``."""
    if report.index_name != backend.index_name:
        raise PublishRefused("validation report is for a different index")
    if not report.ok:
        raise PublishRefused("validation failed: " + "; ".join(report.problems))
    client, alias = backend.client, backend.alias
    before = alias_targets(client, alias)
    actions: list[dict[str, Any]] = [
        {"remove": {"index": i, "alias": alias}} for i in before if i != backend.index_name
    ]
    actions.append({"add": {"index": backend.index_name, "alias": alias}})
    client.indices.update_aliases(body={"actions": actions})  # one request: atomic swap
    after = alias_targets(client, alias)
    log.info("alias published", extra={"alias": alias, "before": before, "after": after})
    return {"before": before, "after": after}


def reconcile_projection(store: RecordStore, backend: OpenSearchBackend) -> dict[str, int]:
    """Make PostgreSQL's ``indexed_version_seq`` mirror the *published* index (may lower it)."""
    held: dict[str, int] = {}
    for hit in _scan(backend.client, backend.index_name):
        seq = hit["_source"].get("version_seq")
        if isinstance(seq, int):
            held[str(hit["_id"])] = seq
    changed = same = 0
    after = None
    while True:
        page = store.page_records(after, PAGE)
        if not page:
            break
        after = page[-1].record_id
        for r in page:
            want = held.get(str(r.record_id))
            if r.indexed_version_seq == want and (
                want is None or r.indexed_index == backend.index_name
            ):
                same += 1
            else:
                # compare-and-set on the value we observed: a worker that advanced the
                # bookkeeping meanwhile is never overwritten by this (older) observation
                if store.set_projection(
                    r.record_id, want, backend.index_name, expect=r.indexed_version_seq
                ):
                    changed += 1
                else:
                    same += 1
    return {"unchanged": same, "updated": changed}


def build_validate_publish(
    store: RecordStore,
    backend: OpenSearchBackend,
    *,
    require_vectors: bool,
    publish: bool,
    wait_s: float = 30.0,
    attempts: int = 3,
) -> dict[str, Any]:
    """Build a generation, validate it with writers excluded, publish, reconcile.

    The slow build runs without any lock (workers keep projecting into the serving index). Then
    the generation lock is taken exclusively and the generation is validated against PostgreSQL:
    anything a worker changed during the build shows up as a mismatch and the build is simply
    repeated (idempotent) up to ``attempts`` times. Events committed *after* validation wait in
    the outbox and are projected into the new serving generation.
    """
    last: ValidationReport | None = None
    built: BuildReport | None = None
    for attempt in range(1, attempts + 1):
        built = build_generation(store, backend, require_vectors=require_vectors)
        with generation_exclusive(store.conn, wait_s=wait_s):
            last = validate_generation(store, backend, require_vectors=require_vectors)
            if last.ok or not publish:
                out: dict[str, Any] = {
                    "attempt": attempt,
                    "build": built.__dict__,
                    "validation": last,
                }
                if last.ok and publish:
                    out["published"] = publish_generation(backend, last)
                    out["reconciled"] = reconcile_projection(store, backend)
                return out
        log.warning("generation changed during build; rebuilding", extra={"attempt": attempt})
    assert last is not None and built is not None
    return {"attempt": attempts, "build": built.__dict__, "validation": last}


def rollback_generation(store: RecordStore, backend_old: OpenSearchBackend) -> dict[str, Any]:
    """Point the alias back at ``backend_old``'s (kept, untouched) index, then reconcile.

    The old index is checked against its *own* mapping first. It is a snapshot as of the last
    time it was written, so the report says how far it lags PostgreSQL; ``index sync`` with the
    matching ``CONTEXTFORGE_INDEX_SCHEMA_VERSION`` brings it current.
    """
    with generation_exclusive(store.conn):  # no worker writes while the alias moves
        backend_old.check_generation()
        rep = validate_generation(store, backend_old, require_vectors=False)
        client, alias = backend_old.client, backend_old.alias
        before = alias_targets(client, alias)
        actions: list[dict[str, Any]] = [
            {"remove": {"index": i, "alias": alias}} for i in before if i != backend_old.index_name
        ]
        actions.append({"add": {"index": backend_old.index_name, "alias": alias}})
        client.indices.update_aliases(body={"actions": actions})
        rec = reconcile_projection(store, backend_old)
    return {
        "alias_before": before,
        "alias_after": alias_targets(client, alias),
        "lag_vs_postgres": {
            "missing_in_index": rep.missing_in_index,
            "version_mismatch": rep.version_mismatch,
            "hash_mismatch": rep.hash_mismatch,
        },
        "reconciled": rec,
    }
