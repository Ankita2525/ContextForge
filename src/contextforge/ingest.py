"""Ingest orchestration: connector -> PostgreSQL authority -> (separately) search projection."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from contextforge.config import Settings
from contextforge.connectors.git_docs import (
    GitDocsError,
    build_drafts,
    open_snapshot,
    read_blobs,
)
from contextforge.connectors.github_issues import (
    ConnectorLimits,
    GitHubIssuesClient,
    run_issues_sync,
)
from contextforge.db.store import CheckpointConflict, RecordStore
from contextforge.domain import StoredRecord
from contextforge.logging_setup import redact_text
from contextforge.search.backend import IndexOutcome, SearchBackend, VectorPayload
from contextforge.search.lifecycle import load_vector_payloads
from contextforge.sources import GitDocSource, GitHubRepoSource

log = logging.getLogger("contextforge.ingest")


def limits_from_settings(s: Settings) -> ConnectorLimits:
    return ConnectorLimits(
        timeout_s=s.github_timeout_s,
        max_retries=s.github_max_retries,
        per_page=s.github_per_page,
        max_pages=s.github_max_pages_per_run,
        max_issues=s.github_max_issues_per_run,
        rate_limit_reserve=s.github_rate_limit_reserve,
        max_rate_limit_wait_s=s.github_max_rate_limit_wait_s,
        title_max_chars=s.title_max_chars,
        content_max_chars=s.content_max_chars,
    )


@dataclass
class IngestSummary:
    source_key: str
    mode: str
    status: str
    complete: bool
    applied: dict[str, int] = field(default_factory=dict)
    fetch: dict[str, Any] = field(default_factory=dict)
    checkpoint_since: str | None = None
    error: str | None = None


def ingest_github_issues(
    settings: Settings,
    store: RecordStore,
    source: GitHubRepoSource,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> IngestSummary:
    """One bounded sync run for one allowlisted repository.

    Records are applied idempotently; the checkpoint and run status are saved last, so a crash
    mid-run simply repeats work. Never tombstones anything (see the connector's notes).
    """
    limits = limits_from_settings(settings)
    # Serialise runs of this source: two concurrent syncs could otherwise interleave their
    # checkpoint writes. The lock is non-blocking (a second run fails fast, nothing is written),
    # and the final save is also a compare-and-swap on the checkpoint revision.
    with store.source_lock(source.corpus_id, source.source_key):
        state = store.get_sync_state(source.corpus_id, source.source_key)
        expected_revision = state.revision if state else None
        prior_checkpoint = state.checkpoint if state else {}
        token = settings.github_token.get_secret_value() if settings.github_token else None
        kwargs: dict[str, Any] = {}
        if sleep is not None:
            kwargs["sleep"] = sleep
        with GitHubIssuesClient(
            base_url=settings.github_api_base_url,
            limits=limits,
            token=token,
            transport=transport,
            **kwargs,
        ) as client:
            result = run_issues_sync(client, source, limits, prior_checkpoint or None)

        applied: Counter[str] = Counter()
        for draft in result.drafts:
            applied[store.apply(draft).outcome.value] += 1

        checkpoint = (
            result.next_checkpoint if result.next_checkpoint is not None else prior_checkpoint
        )
        _refuse_regression(prior_checkpoint, checkpoint)
        error = redact_text(result.error)[:300] if result.error else None
        run = {
            "mode": result.mode,
            "stopped_by": result.stopped_by,
            "applied": dict(applied),
            "fetch": result.stats.as_dict(),
        }
        store.save_sync_state(
            source.corpus_id,
            source.source_key,
            source.source_type,
            status=result.status,
            checkpoint=checkpoint,
            run=run,
            error=error,
            success=result.complete,
            expected_revision=expected_revision,
        )
    log.info(
        "ingest finished",
        extra={
            "source_key": source.source_key,
            "mode": result.mode,
            "status": result.status,
            "applied": dict(applied),
            "requests": result.stats.requests,
            "rate_limit_remaining": result.stats.rate_limit_remaining,
        },
    )
    return IngestSummary(
        source_key=source.source_key,
        mode=result.mode,
        status=result.status,
        complete=result.complete,
        applied=dict(applied),
        fetch=result.stats.as_dict(),
        checkpoint_since=checkpoint.get("since") if checkpoint else None,
        error=error,
    )


def _refuse_regression(old: dict[str, Any], new: dict[str, Any]) -> None:
    """A checkpoint watermark never moves backwards (defence in depth beside the CAS)."""
    o, n = old.get("since"), new.get("since")
    if (
        o
        and n
        and datetime.fromisoformat(n.replace("Z", "+00:00"))
        < datetime.fromisoformat(o.replace("Z", "+00:00"))
    ):
        raise CheckpointConflict("refusing to move the sync watermark backwards")


@dataclass
class ProjectionSummary:
    attempted: int = 0
    outcomes: dict[str, int] = field(default_factory=dict)
    remaining_pending: int = 0
    held_back_no_vector: int = 0


def project_pending(
    store: RecordStore,
    backend: SearchBackend,
    *,
    limit: int = 1000,
    allow_missing_vectors: bool = False,
) -> ProjectionSummary:
    """Project records whose current ``version_seq`` is not yet indexed (single bounded pass).

    This is a batch scan, not the transactional outbox (Phase 3). Only INDEXED and DUPLICATE
    outcomes are acknowledged; STALE/CONFLICT/ERROR stay pending and are reported.

    For a vector-capable (v3) index every active record is projected *with* its current verified
    embedding. A record without one is held back (it stays pending and is counted), because an
    externally versioned write of the same ``version_seq`` could not add the vector later. Run
    ``contextforge embed run`` first, or pass ``allow_missing_vectors`` to index it lexical-only.
    """
    pending: Sequence[StoredRecord] = store.pending_projection(limit)
    held = 0
    vectors: dict[Any, VectorPayload] = {}
    if backend.supports_vectors and backend.model_key is not None:
        vectors, _ = load_vector_payloads(store, list(pending), backend.model_key)
        if not allow_missing_vectors:
            ready = [r for r in pending if r.tombstoned or r.record_id in vectors]
            held = len(pending) - len(ready)
            pending = ready
    summary = ProjectionSummary(attempted=len(pending), held_back_no_vector=held)
    by_id = {r.record_id: r for r in pending}
    outcomes: Counter[str] = Counter()
    for res in backend.index_records(pending, vectors):
        outcomes[res.outcome.value] += 1
        if res.outcome in (IndexOutcome.INDEXED, IndexOutcome.DUPLICATE):
            store.mark_indexed(
                res.record_id,
                by_id[res.record_id].version_seq,
                getattr(backend, "index_name", None),
            )
        else:
            log.warning(
                "projection not acknowledged",
                extra={"record_id": str(res.record_id), "outcome": res.outcome.value},
            )
    summary.outcomes = dict(outcomes)
    summary.remaining_pending = store.counts()["pending_projection"]
    return summary


class BulkDeleteRefused(RuntimeError):
    """A deletion pass would remove more than the configured fraction of a source's records."""


@dataclass
class DocIngestSummary:
    source_key: str
    commit: str
    status: str
    dry_run: bool
    documents: int = 0
    sections: int = 0
    applied: dict[str, int] = field(default_factory=dict)
    absent_from_snapshot: int = 0
    tombstoned_absent: int = 0
    deletion_withheld: int = 0  # absent records whose page was unreadable/unverifiable
    stats: dict[str, int] = field(default_factory=dict)
    corpus_fingerprint: str = ""
    manifest: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def ingest_git_docs(
    store: RecordStore | None,
    source: GitDocSource,
    cache_root: Path,
    *,
    download: bool,
    dry_run: bool = False,
    reconcile_deletions: bool = False,
    max_delete_fraction: float = 0.25,
) -> DocIngestSummary:
    """Apply one pinned documentation snapshot to the authority (idempotent, order-safe).

    * A snapshot older than the one already recorded is refused (and per-record ordering by
      ``source_updated_at`` = commit time independently makes old content STALE).
    * By default records absent from the snapshot are only *counted*. With
      ``reconcile_deletions`` they are tombstoned **only if** the snapshot is a complete,
      verified view: the licence blob matched, the commit is strictly newer than the previously
      ingested one, no page was truncated or section-capped, and the page of the absent record was
      read successfully (an unreadable/oversize/non-UTF-8/symlinked page is "unknown", never
      "deleted"). A circuit breaker refuses to remove more than ``max_delete_fraction`` of the
      source's active records in one pass. The tombstone's version time is the snapshot commit
      time, so it is ordered like any other source change and a replayed older snapshot cannot
      resurrect the record.
    * Runs for one source are serialised and the checkpoint is saved by compare-and-swap, after
      every section was applied.
    """
    snap = open_snapshot(source, cache_root, download=download)
    contents, skipped = read_blobs(snap)
    built = build_drafts(snap, contents, skipped)
    summary = DocIngestSummary(
        source_key=source.source_key,
        commit=snap.commit,
        status="ok",
        dry_run=dry_run or store is None,
        documents=len(built.documents),
        sections=len(built.drafts),
        stats=built.stats,
        corpus_fingerprint=built.manifest["corpus_fingerprint_sha256"],
        manifest=built.manifest,
    )
    if dry_run or store is None:
        return summary
    with store.source_lock(source.corpus_id, source.source_key):
        state = store.get_sync_state(source.corpus_id, source.source_key)
        prior = (state.checkpoint if state else {}).get("commit_time")
        if prior and datetime.fromisoformat(prior) > snap.commit_time:
            raise GitDocsError("refusing an older snapshot than the one already ingested")
        strictly_newer = not prior or datetime.fromisoformat(prior) < snap.commit_time
        applied: Counter[str] = Counter()
        for draft in built.drafts:
            applied[store.apply(draft).outcome.value] += 1
        present = {d.source_id for d in built.drafts}
        unknown_paths = (set(e.path for e in snap.files) - set(contents)) | snap.unverifiable_paths
        existing = [
            r for r in store.all_for_source(source.corpus_id, source.source_key)
            if r.draft.source_id not in present
        ]  # fmt: skip
        summary.absent_from_snapshot = len(existing)
        if reconcile_deletions and existing:
            complete = (
                strictly_newer
                and not built.stats.get("pages_truncated")
                and not built.stats.get("pages_section_capped")
            )
            if not complete:
                raise GitDocsError(
                    "deletion reconciliation needs a complete snapshot that is strictly newer "
                    "than the previous one; nothing was deleted"
                )
            to_delete = [
                r
                for r in existing
                if not r.tombstoned and r.draft.extra.get("path") not in unknown_paths
            ]
            summary.deletion_withheld = sum(
                1
                for r in existing
                if not r.tombstoned and r.draft.extra.get("path") in unknown_paths
            )
            active = sum(
                1
                for r in store.all_for_source(source.corpus_id, source.source_key)
                if not r.tombstoned
            )
            if active and len(to_delete) > max_delete_fraction * active:
                raise BulkDeleteRefused(
                    f"{len(to_delete)} of {active} active records would be removed "
                    f"(limit {max_delete_fraction:.0%}); verify the snapshot, then raise the limit"
                )
            for r in to_delete:
                # one transaction per record: the tombstone and its outbox event commit together
                if (
                    store.tombstone(
                        source.corpus_id, r.draft.source_id, snap.commit_time
                    ).outcome.value
                    == "tombstoned"
                ):
                    summary.tombstoned_absent += 1
        summary.applied = dict(applied)
        store.save_sync_state(
            source.corpus_id,
            source.source_key,
            built.drafts[0].source_type,
            status="ok",
            checkpoint={
                "commit": snap.commit,
                "commit_time": snap.commit_time.isoformat(),
                "corpus_fingerprint_sha256": summary.corpus_fingerprint,
                "documents": summary.documents,
                "sections": summary.sections,
                "scope": "pinned_snapshot",
            },
            run={
                "mode": "git_snapshot",
                "applied": dict(applied),
                "absent_from_snapshot": summary.absent_from_snapshot,
                "tombstoned_absent": summary.tombstoned_absent,
                "deletion_withheld": summary.deletion_withheld,
                "stats": built.stats,
            },
            error=None,
            success=True,
            expected_revision=state.revision if state else None,
        )
    log.info(
        "doc ingest finished",
        extra={
            "source_key": source.source_key,
            "commit": snap.commit[:12],
            "applied": dict(applied),
            "sections": summary.sections,
            "tombstoned": summary.tombstoned_absent,
        },
    )
    return summary
