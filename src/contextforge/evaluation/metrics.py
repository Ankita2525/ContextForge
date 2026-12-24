"""Ranking metrics and paired-bootstrap statistics. Pure functions, no I/O.

Conventions (stated here so reported numbers are interpretable):

* The ranked list holds *distinct documents* (the evaluation unit), best first; only the first
  ``k`` are scored. Duplicates after the first occurrence are ignored.
* Graded relevance ``0, 1, 2`` (see ``eval/README.md``). Unjudged documents count as 0.
* **nDCG@k** uses linear gain and a ``log2(rank + 1)`` discount:
  ``DCG = sum_i g_i / log2(i + 1)``; the ideal ranking sorts all judged grades descending.
* **Recall@k** is binary (grade >= 1 is relevant): ``|relevant in top k| / |relevant|``.
* **MRR@k** is the reciprocal rank of the first relevant (grade >= 1) document within ``k``,
  else 0.
* A query with **no relevant document** has undefined nDCG/Recall/MRR. Such queries are *excluded*
  from the averages (``None`` is returned) and analysed separately, never counted as 0 or 1.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


def _dedupe(ranked: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for d in ranked:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def dcg(grades: Sequence[int]) -> float:
    return sum(g / math.log2(i + 2) for i, g in enumerate(grades))


def ndcg_at_k(ranked: Sequence[str], qrels: Mapping[str, int], k: int = 10) -> float | None:
    ideal = sorted((g for g in qrels.values() if g > 0), reverse=True)[:k]
    if not ideal:
        return None
    top = _dedupe(ranked)[:k]
    return dcg([qrels.get(d, 0) for d in top]) / dcg(ideal)


def recall_at_k(ranked: Sequence[str], qrels: Mapping[str, int], k: int = 10) -> float | None:
    relevant = {d for d, g in qrels.items() if g > 0}
    if not relevant:
        return None
    return len(relevant & set(_dedupe(ranked)[:k])) / len(relevant)


def mrr_at_k(ranked: Sequence[str], qrels: Mapping[str, int], k: int = 10) -> float | None:
    relevant = {d for d, g in qrels.items() if g > 0}
    if not relevant:
        return None
    for i, d in enumerate(_dedupe(ranked)[:k], start=1):
        if d in relevant:
            return 1.0 / i
    return 0.0


def judged_fraction(ranked: Sequence[str], judged: set[str], k: int = 10) -> float:
    top = _dedupe(ranked)[:k]
    return sum(1 for d in top if d in judged) / len(top) if top else 1.0


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else float("nan")


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile (the numpy default), ``q`` in [0, 100]."""
    if not values:
        return float("nan")
    s = sorted(values)
    pos = (len(s) - 1) * q / 100.0
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


@dataclass(frozen=True)
class PairedComparison:
    n: int
    mean_a: float
    mean_b: float
    mean_delta: float  # mean(b - a), per query
    ci_low: float
    ci_high: float
    wins_b: int
    losses_b: int
    ties: int
    resamples: int
    seed: int

    @property
    def ci_excludes_zero(self) -> bool:
        return self.ci_low > 0 or self.ci_high < 0


def paired_bootstrap(
    a: Sequence[float],
    b: Sequence[float],
    *,
    resamples: int = 10_000,
    seed: int = 20261222,
    alpha: float = 0.05,
    tie_eps: float = 1e-9,
) -> PairedComparison:
    """Percentile bootstrap CI for the mean per-query difference ``b - a`` (queries resampled)."""
    if len(a) != len(b):
        raise ValueError("paired samples must have the same length")
    n = len(a)
    if n == 0:
        raise ValueError("no queries to compare")
    deltas = [y - x for x, y in zip(a, b, strict=True)]
    rng = random.Random(seed)  # noqa: S311 - seeded statistics, not cryptography
    means = sorted(mean([deltas[rng.randrange(n)] for _ in range(n)]) for _ in range(resamples))
    low = percentile(means, 100 * alpha / 2)
    high = percentile(means, 100 * (1 - alpha / 2))
    return PairedComparison(
        n=n,
        mean_a=mean(a),
        mean_b=mean(b),
        mean_delta=mean(deltas),
        ci_low=low,
        ci_high=high,
        wins_b=sum(1 for d in deltas if d > tie_eps),
        losses_b=sum(1 for d in deltas if d < -tie_eps),
        ties=sum(1 for d in deltas if abs(d) <= tie_eps),
        resamples=resamples,
        seed=seed,
    )
