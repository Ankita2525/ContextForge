"""Batch embedding job: PostgreSQL records -> ``record_embeddings`` (derived, rebuildable).

Not the Phase 3 worker: a single bounded pass the operator runs explicitly. Unchanged inputs are
never re-embedded: a row whose input fingerprint still matches only gets its version metadata
refreshed.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from contextforge.db.store import EmbeddingRow, RecordStore
from contextforge.retrieval.embeddings import (
    Embedder,
    EmbeddingError,
    input_fingerprint,
    pack_vector,
    passage_text,
    unpack_vector,
    validate_vector,
)

log = logging.getLogger("contextforge.embed")


@dataclass
class EmbedSummary:
    model_key: str
    embedded: int = 0
    refreshed_metadata_only: int = 0
    truncated_inputs: int = 0
    discarded_stale: int = 0  # computed for a version that was superseded before it could be saved
    tokens: int = 0
    batches: int = 0
    seconds: float = 0.0
    coverage: dict[str, int] = field(default_factory=dict)

    @property
    def records_per_second(self) -> float:
        return round(self.embedded / self.seconds, 2) if self.seconds and self.embedded else 0.0


def embed_pending(
    store: RecordStore,
    embedder: Embedder,
    *,
    batch_size: int = 16,
    max_records: int | None = None,
    source_type: str | None = None,
) -> EmbedSummary:
    """Embed every active record that lacks a current embedding for ``embedder.model_key``."""
    summary = EmbedSummary(model_key=embedder.model_key)
    seen: set[object] = set()
    started = time.perf_counter()
    while max_records is None or summary.embedded + summary.refreshed_metadata_only < max_records:
        done = summary.embedded + summary.refreshed_metadata_only
        take = batch_size if max_records is None else min(batch_size, max_records - done)
        cands = [
            c
            for c in store.embedding_candidates(embedder.model_key, take, source_type)
            if c[0].record_id not in seen
        ]
        if not cands:
            break
        todo = []
        for rec, emb in cands:
            seen.add(rec.record_id)
            text = passage_text(rec.draft.title, rec.draft.content)
            fp = input_fingerprint(embedder.model_key, text)
            if emb is not None and emb.input_fingerprint == fp and emb.dim == embedder.dim:
                # Same exact input => same vector. Re-validate it, then just re-stamp versions.
                validate_vector(unpack_vector(emb.vector, emb.dim), embedder.dim)
                saved = store.save_embedding(
                    EmbeddingRow(
                        rec.record_id,
                        emb.model_key,
                        fp,
                        rec.version_seq,
                        rec.content_hash,
                        emb.dim,
                        emb.vector,
                        emb.token_count,
                        emb.truncated,
                    )
                )
                if saved:
                    summary.refreshed_metadata_only += 1
                else:
                    summary.discarded_stale += 1
            else:
                todo.append((rec, fp, text))
        if todo:
            results = embedder.embed_passages([t[2] for t in todo])
            if len(results) != len(todo):
                raise EmbeddingError("embedder returned a different number of vectors")
            for (rec, fp, _), res in zip(todo, results, strict=True):
                vec = validate_vector(res.vector, embedder.dim)
                saved = store.save_embedding(
                    EmbeddingRow(
                        rec.record_id,
                        embedder.model_key,
                        fp,
                        rec.version_seq,
                        rec.content_hash,
                        embedder.dim,
                        pack_vector(vec),
                        res.token_count,
                        res.truncated,
                    )
                )
                if not saved:  # the record moved on while we computed: the vector is stale
                    summary.discarded_stale += 1
                    continue
                summary.embedded += 1
                summary.tokens += res.token_count
                summary.truncated_inputs += int(res.truncated)
        summary.batches += 1
    summary.seconds = round(time.perf_counter() - started, 2)
    summary.coverage = store.embedding_coverage(embedder.model_key)
    log.info(
        "embedding pass finished",
        extra={
            "model": embedder.model_key,
            "embedded": summary.embedded,
            "seconds": summary.seconds,
        },
    )
    return summary
