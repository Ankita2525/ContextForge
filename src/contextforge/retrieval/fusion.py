"""Reciprocal rank fusion (RRF) and document-level aggregation. Pure, deterministic, no I/O.

RRF (Cormack, Clarke & Buettcher, SIGIR 2009), unweighted::

    fused(d) = sum over retrieval arms a that returned d of  1 / (k + rank_a(d))

* ``rank_a(d)`` is the 1-based position of ``d`` in arm ``a``'s ordered candidate list
  (rank origin = 1). Raw arm scores are *not* used: BM25 and cosine scales are not comparable.
* A document appearing twice in one arm's list counts once, at its best (first) rank.
* A document missing from an arm simply contributes nothing for that arm.
* ``k`` is configurable and bounded (default 60, the value from the original paper).
* Ordering: higher fused score first; ties broken by the best (smallest) per-arm rank, then
  by key ascending, so the output is a pure function of the inputs.

Collapsing to the evaluation unit (a *document*) happens after ranking and is the same function
for every retriever: the first (best-ranked) section of each parent keeps the parent's place.
"""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

K = TypeVar("K", bound=Hashable)
MIN_K, MAX_K = 1, 1000


@dataclass(frozen=True)
class FusedItem:
    key: str
    fused_score: float
    ranks: Mapping[str, int]  # arm name -> 1-based rank in that arm
    scores: Mapping[str, float] = field(default_factory=dict)  # arm name -> raw arm score


def rrf(
    arms: Mapping[str, Sequence[tuple[str, float]]], *, k: int = 60, limit: int | None = None
) -> list[FusedItem]:
    """Fuse ordered ``(key, raw_score)`` candidate lists, one per arm."""
    if not MIN_K <= k <= MAX_K:
        raise ValueError(f"k must be between {MIN_K} and {MAX_K}")
    ranks: dict[str, dict[str, int]] = {}
    raw: dict[str, dict[str, float]] = {}
    for arm in sorted(arms):  # sorted: result must not depend on dict insertion order
        for position, (key, score) in enumerate(arms[arm], start=1):
            if arm in ranks.get(key, {}):
                continue  # duplicate within one arm: the best (first) rank wins
            ranks.setdefault(key, {})[arm] = position
            raw.setdefault(key, {})[arm] = score
    items = [
        FusedItem(key, sum(1.0 / (k + r) for r in per_arm.values()), per_arm, raw[key])
        for key, per_arm in ranks.items()
    ]
    items.sort(key=lambda it: (-it.fused_score, min(it.ranks.values()), it.key))
    return items[:limit] if limit is not None else items


def collapse_to_parents(
    ordered: Sequence[tuple[K, str]],
) -> list[tuple[K, str, int]]:
    """Keep the best-ranked item of each parent. Input ``(item, parent_key)`` in rank order.

    Returns ``(item, parent_key, n_sections_seen)`` in the same relative order, where the count
    is how many candidate sections of that parent were present in the input.
    """
    counts: dict[str, int] = {}
    for _, parent in ordered:
        counts[parent] = counts.get(parent, 0) + 1
    seen: set[str] = set()
    out: list[tuple[K, str, int]] = []
    for item, parent in ordered:
        if parent in seen:
            continue
        seen.add(parent)
        out.append((item, parent, counts[parent]))
    return out
