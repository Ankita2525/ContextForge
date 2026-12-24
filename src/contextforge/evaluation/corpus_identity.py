"""Evaluation corpus identity: what exactly was searched, proven from live state.

The original freeze (``eval/FROZEN.json``) pins the *sources* (manifest fingerprints copied from a
``sync_state`` checkpoint) and the query/judgment files. That is not enough to prove the retrieved
corpus: a section could change under an unchanged parent and checkpoint, or the index could drift
from PostgreSQL. This module closes that gap.

* **Authority fingerprint**: SHA-256 over the canonical eligible records (public, active
  ``doc_section``), one line per record, sorted by ``record_id``: record ID, source ID, parent
  document, ``version_seq``, content hash and the *embedding input fingerprint recomputed from the
  record text* (so it is reproducible from the pinned snapshot without running the model).
* **Index fingerprint**: the same eligible set read back from the live index by an independent
  scan: record ID, ``version_seq``, the engine's external ``_version``, content hash, embedding
  model and embedding fingerprint.
* **Consistency**: every eligible record must exist exactly once in the index with matching
  version/hash/vector model/fingerprint, and the embedding cache row must be current. Missing,
  extra or mismatching documents raise ``CorpusDrift``; the fingerprints are never produced from an
  inconsistent corpus.
* **Topology** is read from the cluster, not assumed.
* **Stability**: ``stable_identity`` computes the identity before and after a run; any difference
  invalidates the run.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from opensearchpy import helpers

from contextforge.db.store import RecordStore
from contextforge.domain import SourceType, StoredRecord
from contextforge.retrieval.embeddings import input_fingerprint, passage_text
from contextforge.search.lifecycle import alias_targets
from contextforge.search.opensearch_backend import OpenSearchBackend, scope_filters

IDENTITY_VERSION = 1


class CorpusDrift(RuntimeError):
    """The evaluation corpus is inconsistent or differs from what was frozen."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems[:8]) + (" ..." if len(problems) > 8 else ""))
        self.problems = problems


@dataclass(frozen=True)
class CorpusIdentity:
    identity_version: int
    authority_sha256: str
    index_sha256: str
    eligible_records: int
    eligible_documents: int
    model_key: str
    index_name: str
    index_schema_version: int
    alias_targets: list[str]
    topology: dict[str, Any] = field(default_factory=dict)

    def comparable(self) -> dict[str, Any]:
        """The fields a frozen identity must reproduce (topology and index name may differ)."""
        return {
            "identity_version": self.identity_version,
            "authority_sha256": self.authority_sha256,
            "index_sha256": self.index_sha256,
            "eligible_records": self.eligible_records,
            "eligible_documents": self.eligible_documents,
            "model_key": self.model_key,
            "index_schema_version": self.index_schema_version,
        }

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def eligible(record: StoredRecord) -> bool:
    d = record.draft
    return (
        d.source_type is SourceType.DOC_SECTION
        and d.corpus_id == "public"
        and d.visibility.value == "public"
        and not record.tombstoned
    )


def eligible_authority(store: RecordStore) -> list[StoredRecord]:
    out: list[StoredRecord] = []
    after = None
    while True:
        page = store.page_records(after, 500)
        if not page:
            break
        after = page[-1].record_id
        out.extend(r for r in page if eligible(r))
    return sorted(out, key=lambda r: str(r.record_id))


def authority_lines(records: list[StoredRecord], model_key: str) -> list[str]:
    return [
        "|".join(
            (
                str(r.record_id),
                r.draft.source_id,
                str(r.draft.extra.get("parent_id", "")),
                str(r.version_seq),
                r.content_hash,
                input_fingerprint(model_key, passage_text(r.draft.title, r.draft.content)),
            )
        )
        for r in records
    ]


def index_rows(backend: OpenSearchBackend) -> dict[str, dict[str, Any]]:
    """Independent scan of the eligible documents in the physical index (not PostgreSQL)."""
    q = {
        "query": {
            "bool": {"filter": [*scope_filters(None, None, "doc_section")]},
        },
        "version": True,
        "_source": {"excludes": ["embedding", "content", "title"]},
    }
    backend.client.indices.refresh(index=backend.index_name)
    rows: dict[str, dict[str, Any]] = {}
    for hit in helpers.scan(
        backend.client, index=backend.index_name, query=q, size=500, preserve_order=False
    ):
        s = hit["_source"]
        rows[str(hit["_id"])] = {
            "seq": s.get("version_seq"),
            "engine_version": hit.get("_version"),
            "hash": s.get("content_hash"),
            "model": s.get("embedding_model"),
            "fingerprint": s.get("embedding_fingerprint"),
        }
    return rows


def topology(backend: OpenSearchBackend) -> dict[str, Any]:
    h = backend.client.cluster.health()
    info = backend.client.info()
    return {
        "number_of_nodes": h.get("number_of_nodes"),
        "number_of_data_nodes": h.get("number_of_data_nodes"),
        "status": h.get("status"),
        "active_primary_shards": h.get("active_primary_shards"),
        "active_shards": h.get("active_shards"),
        "unassigned_shards": h.get("unassigned_shards"),
        "opensearch_version": (info.get("version") or {}).get("number"),
        "cluster_name": info.get("cluster_name"),
    }


def compute_identity(
    store: RecordStore, backend: OpenSearchBackend, model_key: str
) -> CorpusIdentity:
    """Compute the live eligible corpus identity, or raise ``CorpusDrift`` listing why not."""
    problems: list[str] = []
    targets = alias_targets(backend.client, backend.alias)
    if targets != [backend.index_name]:
        problems.append(
            f"alias {backend.alias!r} resolves to {targets}, expected one serving index"
        )
    if backend.model_key != model_key:
        problems.append("the backend is bound to a different embedding model than the evaluation")

    recs = eligible_authority(store)
    if not recs:
        problems.append("no eligible documentation records in the authority")
    rows = index_rows(backend)
    by_id = {str(r.record_id): r for r in recs}
    missing = sorted(set(by_id) - set(rows))
    extra = sorted(set(rows) - set(by_id))
    if missing:
        problems.append(f"{len(missing)} eligible records missing from the index")
    if extra:
        problems.append(f"{len(extra)} eligible-scope index documents have no eligible record")

    cache = store.embeddings_for(model_key, [r.record_id for r in recs])
    mism = {"version": 0, "hash": 0, "engine": 0, "model": 0, "fingerprint": 0, "cache": 0}
    for rid, r in by_id.items():
        fp = input_fingerprint(model_key, passage_text(r.draft.title, r.draft.content))
        row = cache.get(r.record_id)
        if (
            row is None
            or row.record_version_seq != r.version_seq
            or row.content_hash != r.content_hash
            or row.input_fingerprint != fp
        ):
            mism["cache"] += 1
        d = rows.get(rid)
        if d is None:
            continue
        mism["version"] += d["seq"] != r.version_seq
        mism["engine"] += d["engine_version"] != r.version_seq
        mism["hash"] += d["hash"] != r.content_hash
        mism["model"] += d["model"] != model_key
        mism["fingerprint"] += d["fingerprint"] != fp
    names = {
        "version": "version_seq mismatches between authority and index",
        "engine": "engine external-version mismatches",
        "hash": "content hash mismatches",
        "model": "documents without the evaluation's embedding model",
        "fingerprint": "embedding input fingerprint mismatches",
        "cache": "eligible records without a current embedding cache row",
    }
    problems += [f"{n} {names[k]}" for k, n in mism.items() if n]
    if problems:
        raise CorpusDrift(problems)

    auth = hashlib.sha256("\n".join(authority_lines(recs, model_key)).encode()).hexdigest()
    idx_lines = [
        "|".join(
            (
                rid,
                str(rows[rid]["seq"]),
                str(rows[rid]["engine_version"]),
                str(rows[rid]["hash"]),
                str(rows[rid]["model"]),
                str(rows[rid]["fingerprint"]),
            )
        )
        for rid in sorted(rows)
    ]
    return CorpusIdentity(
        identity_version=IDENTITY_VERSION,
        authority_sha256=auth,
        index_sha256=hashlib.sha256("\n".join(idx_lines).encode()).hexdigest(),
        eligible_records=len(recs),
        eligible_documents=len({r.draft.extra.get("parent_id") for r in recs}),
        model_key=model_key,
        index_name=backend.index_name,
        index_schema_version=backend.schema_version,
        alias_targets=targets,
        topology=topology(backend),
    )


def require_matches(identity: CorpusIdentity, frozen: dict[str, Any]) -> None:
    """Raise ``CorpusDrift`` unless the live identity reproduces the frozen one."""
    want = frozen["identity"]
    have = identity.comparable()
    diffs = [k for k in want if want[k] != have.get(k)]
    if diffs:
        raise CorpusDrift([f"live corpus differs from the frozen identity in: {', '.join(diffs)}"])


def stable_identity(
    store: RecordStore,
    backend: OpenSearchBackend,
    model_key: str,
    work: Callable[[], Any],
) -> tuple[CorpusIdentity, Any]:
    """Run ``work`` and prove the corpus was identical before and after it."""
    before = compute_identity(store, backend, model_key)
    result = work()
    after = compute_identity(store, backend, model_key)
    if before.comparable() != after.comparable():
        raise CorpusDrift(["the eligible corpus changed while the evaluation was running"])
    return before, result


def supplement_record(
    identity: CorpusIdentity, original_freeze_sha256: str, number: int, note: str
) -> dict[str, Any]:
    return {
        "supplement": number,
        "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "original_freeze_sha256": original_freeze_sha256,
        "post_run_notice": note,
        "identity": identity.comparable(),
        "index_name_at_capture": identity.index_name,
        "topology_at_capture": identity.topology,
    }
