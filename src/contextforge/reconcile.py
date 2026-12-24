"""Authority <-> index reconciliation: detect, repair what is safe, report the rest.

Policy (nothing here ever deletes a document or overwrites one it cannot verify):

====================  =========================================  ================================
Finding               Meaning                                    Action
====================  =========================================  ================================
``missing``           authority record absent from the index     enqueue verified current version
``stale``             index version < authority version          enqueue verified current version
``ahead``             index version > authority version          QUARANTINE: report only
``hash_conflict``     same version, different content hash       requires rebuild (report)
``engine_version``    engine external version != version_seq     requires rebuild (report)
``vector_mismatch``   active doc missing/other-model vector      requires rebuild (report): an
                                                                 external-version write cannot
                                                                 enrich a same-version document
``tombstone_mismatch`` tombstone flag differs                    requires rebuild (report)
``scope_mismatch``    corpus/visibility/ACL differ               requires rebuild (report)
``unexpected``        index document unknown to the authority   QUARANTINE: report only
====================  =========================================  ================================

"Requires rebuild" means: build a fresh generation (``index rebuild``), whose validation proves it
equals PostgreSQL before the alias moves. Reconciliation is idempotent (re-arming an event is
safe), bounded (``limit`` records per batch), resumable (``next_after`` cursor) and, with
``verify``, ends by re-scanning to show what is still wrong.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field

from contextforge.db.store import RecordStore
from contextforge.domain import StoredRecord
from contextforge.outbox import Outbox
from contextforge.retrieval.embeddings import input_fingerprint, passage_text
from contextforge.search.opensearch_backend import OpenSearchBackend

REPAIRABLE = {"missing", "stale"}
REQUIRES_REBUILD = {
    "hash_conflict", "engine_version", "vector_mismatch", "tombstone_mismatch", "scope_mismatch",
}  # fmt: skip
QUARANTINE = {"ahead", "unexpected"}
INCLUDES = (
    "version_seq,content_hash,tombstoned,corpus_id,visibility,acl_principals,"
    "embedding_model,embedding_fingerprint"
)


@dataclass
class ReconcileReport:
    scanned: int = 0
    ok: int = 0
    findings: Counter[str] = field(default_factory=Counter)
    enqueued: int = 0
    bookkeeping_fixed: int = 0
    unexpected_sample: list[str] = field(default_factory=list)
    next_after: str | None = None  # resume cursor; None when the scan is complete

    @property
    def requires_rebuild(self) -> int:
        return sum(self.findings[k] for k in REQUIRES_REBUILD)

    @property
    def quarantined(self) -> int:
        return sum(self.findings[k] for k in QUARANTINE)

    @property
    def clean(self) -> bool:
        return not self.findings

    def merge(self, other: ReconcileReport) -> None:
        self.scanned += other.scanned
        self.ok += other.ok
        self.findings.update(other.findings)
        self.enqueued += other.enqueued
        self.bookkeeping_fixed += other.bookkeeping_fixed
        self.next_after = other.next_after

    def as_dict(self) -> dict[str, object]:
        return {
            "scanned": self.scanned,
            "ok": self.ok,
            "findings": dict(self.findings),
            "enqueued_for_repair": self.enqueued,
            "requires_rebuild": self.requires_rebuild,
            "quarantined_report_only": self.quarantined,
            "bookkeeping_corrected": self.bookkeeping_fixed,
            "unexpected_sample": self.unexpected_sample,
            "next_after": self.next_after,
            "clean": self.clean,
        }


def classify(
    rec: StoredRecord, doc: dict[str, object] | None, backend: OpenSearchBackend
) -> str | None:
    """Return the finding for one record, or None if the index document is exactly right."""
    if doc is None:
        return "missing"
    src = doc.get("_source") or {}
    assert isinstance(src, dict)
    seq = src.get("version_seq")
    if not isinstance(seq, int) or isinstance(seq, bool):
        return "engine_version"
    if seq < rec.version_seq:
        return "stale"
    if seq > rec.version_seq:
        return "ahead"
    if doc.get("_version") != seq:
        return "engine_version"
    if src.get("content_hash") != rec.content_hash:
        return "hash_conflict"
    if src.get("tombstoned") != rec.tombstoned:
        return "tombstone_mismatch"
    d = rec.draft
    if (
        src.get("corpus_id") != d.corpus_id
        or src.get("visibility") != d.visibility.value
        or list(src.get("acl_principals") or []) != list(d.acl_principals)
    ):
        return "scope_mismatch"
    if backend.supports_vectors and backend.model_key is not None:
        if rec.tombstoned:
            if src.get("embedding_model") is not None:
                return "vector_mismatch"
        else:
            want = input_fingerprint(backend.model_key, passage_text(d.title, d.content))
            if (
                src.get("embedding_model") != backend.model_key
                or src.get("embedding_fingerprint") != want
            ):
                return "vector_mismatch"
    return None


def reconcile_batch(
    store: RecordStore,
    backend: OpenSearchBackend,
    *,
    after: uuid.UUID | None = None,
    limit: int = 500,
    repair: bool = True,
) -> ReconcileReport:
    rep = ReconcileReport()
    page = store.page_records(after, limit)
    if not page:
        return rep
    docs = backend.get_docs([str(r.record_id) for r in page], INCLUDES)
    ob = Outbox(store.conn, "reconcile")
    for r in page:
        rep.scanned += 1
        doc = docs.get(str(r.record_id))
        finding = classify(r, doc, backend)
        if finding is None:
            rep.ok += 1
            if (
                repair
                and (
                    r.indexed_version_seq != r.version_seq or r.indexed_index != backend.index_name
                )
                and store.set_projection(
                    r.record_id, r.version_seq, backend.index_name, expect=r.indexed_version_seq
                )
            ):
                rep.bookkeeping_fixed += 1
            continue
        rep.findings[finding] += 1
        if not repair:
            continue
        if finding in REPAIRABLE:
            seen = None if doc is None else (doc.get("_source") or {}).get("version_seq")
            if r.indexed_version_seq != seen and store.set_projection(
                r.record_id, seen if isinstance(seen, int) else None, backend.index_name,
                expect=r.indexed_version_seq,
            ):  # fmt: skip
                rep.bookkeeping_fixed += 1
            if ob.enqueue(
                r.record_id, r.draft.corpus_id, r.version_seq, "reconcile",
                "tombstone" if r.tombstoned else "upsert",
            ):  # fmt: skip
                rep.enqueued += 1
    rep.next_after = str(page[-1].record_id) if len(page) == limit else None
    return rep


def find_unexpected(
    store: RecordStore, backend: OpenSearchBackend, sample: int = 20, chunk: int = 500
) -> tuple[int, list[str]]:
    """Index documents the authority has never heard of. Reported, never touched."""
    count = 0
    shown: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        nonlocal count
        if not buf:
            return
        known = {
            str(r["record_id"])
            for r in store.conn.execute(
                "SELECT record_id FROM records WHERE record_id = ANY(%s::uuid[])", (buf,)
            )
        }
        for i in buf:
            if i not in known:
                count += 1
                if len(shown) < sample:
                    shown.append(i)
        buf.clear()

    for i in backend.all_ids():
        try:
            uuid.UUID(i)
        except ValueError:
            count += 1  # a non-UUID ID cannot come from this system
            if len(shown) < sample:
                shown.append(i)
            continue
        buf.append(i)
        if len(buf) >= chunk:
            flush()
    flush()
    return count, shown


def reconcile(
    store: RecordStore,
    backend: OpenSearchBackend,
    *,
    limit: int = 500,
    max_batches: int | None = None,
    repair: bool = True,
    after: uuid.UUID | None = None,
    unexpected: bool = True,
) -> ReconcileReport:
    """Scan (and optionally repair) in bounded batches; resumable via ``next_after``."""
    total = ReconcileReport()
    cursor = after
    batches = 0
    while True:
        rep = reconcile_batch(store, backend, after=cursor, limit=limit, repair=repair)
        total.merge(rep)
        batches += 1
        if rep.next_after is None:
            break
        cursor = uuid.UUID(rep.next_after)
        if max_batches is not None and batches >= max_batches:
            break
    if unexpected and after is None and total.next_after is None:
        n, sample = find_unexpected(store, backend)
        if n:
            total.findings["unexpected"] += n
            total.unexpected_sample = sample
    return total
