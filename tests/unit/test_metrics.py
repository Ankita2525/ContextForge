"""Ranking metrics against small, hand-computed examples; bootstrap determinism."""

from __future__ import annotations

import math

import pytest

from contextforge.evaluation.metrics import (
    judged_fraction,
    mrr_at_k,
    ndcg_at_k,
    paired_bootstrap,
    percentile,
    recall_at_k,
)

QRELS = {"d1": 2, "d2": 1, "d3": 0, "d4": 1}


def test_ndcg_hand_computed() -> None:
    # ranking d3(0), d1(2), d2(1): DCG = 0/log2(2) + 2/log2(3) + 1/log2(4)
    dcg = 2 / math.log2(3) + 1 / math.log2(4)
    # ideal grades sorted: 2, 1, 1: IDCG = 2/log2(2) + 1/log2(3) + 1/log2(4)
    idcg = 2 / math.log2(2) + 1 / math.log2(3) + 1 / math.log2(4)
    assert ndcg_at_k(["d3", "d1", "d2"], QRELS, 10) == pytest.approx(dcg / idcg)
    assert ndcg_at_k(["d1", "d2", "d4"], QRELS, 10) == pytest.approx(1.0)  # the ideal order
    assert ndcg_at_k(["zz"], QRELS, 10) == 0.0
    assert ndcg_at_k(["d1", "d2", "d4"], QRELS, 1) == pytest.approx(1.0)  # IDCG also cut at k


def test_recall_is_binary_over_grades_at_least_one() -> None:
    assert recall_at_k(["d1", "d3", "d9"], QRELS, 10) == pytest.approx(1 / 3)  # d1 of {d1,d2,d4}
    assert recall_at_k(["d1", "d2", "d4"], QRELS, 2) == pytest.approx(2 / 3)  # cut at k=2
    assert recall_at_k([], QRELS, 10) == 0.0


def test_mrr_uses_the_first_relevant_within_k() -> None:
    assert mrr_at_k(["d3", "d9", "d2"], QRELS, 10) == pytest.approx(1 / 3)
    assert mrr_at_k(["d3", "d9", "d2"], QRELS, 2) == 0.0  # relevant doc is beyond k
    assert mrr_at_k(["d1"], QRELS, 10) == 1.0


def test_duplicates_in_a_ranking_are_ignored_after_their_first_occurrence() -> None:
    assert ndcg_at_k(["d1", "d1", "d2", "d4"], QRELS, 10) == pytest.approx(1.0)
    assert recall_at_k(["d1", "d1", "d1"], QRELS, 10) == pytest.approx(1 / 3)


def test_queries_without_a_relevant_document_are_undefined_not_zero() -> None:
    none_relevant = {"d1": 0, "d2": 0}
    assert ndcg_at_k(["d1"], none_relevant) is None
    assert recall_at_k(["d1"], none_relevant) is None
    assert mrr_at_k(["d1"], none_relevant) is None
    assert ndcg_at_k(["d1"], {}) is None


def test_judged_fraction() -> None:
    assert judged_fraction(["a", "b", "c", "d"], {"a", "c"}, 4) == 0.5
    assert judged_fraction([], set(), 10) == 1.0


def test_percentile_linear_interpolation() -> None:
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([5.0], 95) == 5.0
    assert percentile([1, 2, 3, 4, 5], 100) == 5 and percentile([1, 2, 3, 4, 5], 0) == 1
    assert math.isnan(percentile([], 50))


def test_paired_bootstrap_is_deterministic_and_counts_wins_losses_ties() -> None:
    a = [0.2, 0.4, 0.5, 0.5, 0.9]
    b = [0.3, 0.6, 0.5, 0.4, 0.9]
    r1 = paired_bootstrap(a, b, resamples=2000, seed=7)
    r2 = paired_bootstrap(a, b, resamples=2000, seed=7)
    assert r1 == r2  # same seed, same answer
    assert (r1.wins_b, r1.losses_b, r1.ties) == (2, 1, 2)
    assert r1.mean_delta == pytest.approx(sum(y - x for x, y in zip(a, b, strict=True)) / 5)
    assert r1.ci_low <= r1.mean_delta <= r1.ci_high
    assert paired_bootstrap(a, b, resamples=2000, seed=8) != r1  # the seed matters


def test_bootstrap_ci_excludes_zero_for_a_consistent_improvement_and_not_for_noise() -> None:
    base = [0.1 * (i % 5) for i in range(40)]
    better = [x + 0.2 for x in base]
    assert paired_bootstrap(base, better, resamples=2000).ci_excludes_zero
    noise = [x + (0.05 if i % 2 else -0.05) for i, x in enumerate(base)]
    assert not paired_bootstrap(base, noise, resamples=2000).ci_excludes_zero


def test_bootstrap_rejects_unpaired_or_empty_input() -> None:
    with pytest.raises(ValueError):
        paired_bootstrap([1.0], [1.0, 2.0])
    with pytest.raises(ValueError):
        paired_bootstrap([], [])
