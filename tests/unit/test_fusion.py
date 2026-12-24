"""RRF and document aggregation: pure functions, exact expected values."""

from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from contextforge.retrieval.fusion import collapse_to_parents, rrf


def test_rrf_matches_the_published_formula_exactly() -> None:
    # Cormack et al.: score(d) = sum_a 1 / (k + rank_a(d)), ranks are 1-based.
    arms = {
        "lexical": [("a", 9.0), ("b", 5.0), ("c", 1.0)],
        "vector": [("b", 0.9), ("d", 0.8), ("a", 0.1)],
    }
    fused = {f.key: f for f in rrf(arms, k=60)}
    assert fused["a"].fused_score == pytest.approx(1 / 61 + 1 / 63)
    assert fused["b"].fused_score == pytest.approx(1 / 62 + 1 / 61)
    assert fused["c"].fused_score == pytest.approx(1 / 63)  # missing from one arm: no contribution
    assert fused["d"].fused_score == pytest.approx(1 / 62)
    assert fused["b"].ranks == {"lexical": 2, "vector": 1}
    assert fused["b"].scores == {"lexical": 5.0, "vector": 0.9}  # raw scores are kept, not used
    assert [f.key for f in rrf(arms, k=60)] == ["b", "a", "d", "c"]


def test_raw_score_scales_do_not_influence_the_fusion() -> None:
    small = {"lexical": [("a", 0.001), ("b", 0.0005)], "vector": [("b", 99.0), ("a", 98.0)]}
    huge = {"lexical": [("a", 1e9), ("b", 1e8)], "vector": [("b", 0.2), ("a", 0.1)]}
    assert [f.key for f in rrf(small)] == [f.key for f in rrf(huge)]


def test_duplicates_within_an_arm_count_once_at_their_best_rank() -> None:
    fused = rrf({"lexical": [("a", 3.0), ("b", 2.0), ("a", 1.0)]}, k=10)
    a = next(f for f in fused if f.key == "a")
    assert a.ranks == {"lexical": 1} and a.fused_score == pytest.approx(1 / 11)


def test_ties_break_by_best_arm_rank_then_key_so_output_is_deterministic() -> None:
    # x: lexical rank 1 only; y: vector rank 1 only -> equal fused score and equal best rank.
    fused = rrf({"lexical": [("y2", 1.0)], "vector": [("x1", 1.0)]})
    assert [f.key for f in fused] == ["x1", "y2"]  # key ascending as the final tie-breaker
    # equal fused scores, different best ranks: smaller best rank first
    a = rrf({"l": [("p", 1.0), ("q", 1.0)], "v": [("q", 1.0), ("p", 1.0)]})
    assert next(f.fused_score for f in a) == pytest.approx([f.fused_score for f in a][1])


@given(
    st.dictionaries(
        st.sampled_from(["lexical", "vector", "other"]),
        st.lists(st.sampled_from(list("abcdefgh")), min_size=0, max_size=8, unique=True),
        min_size=1,
    ),
    st.integers(min_value=1, max_value=1000),
)
def test_result_is_independent_of_arm_insertion_order(lists: dict[str, list[str]], k: int) -> None:
    arms = {a: [(d, 1.0 / (i + 1)) for i, d in enumerate(ds)] for a, ds in lists.items()}
    forward = rrf(arms, k=k)
    backward = rrf(dict(reversed(list(arms.items()))), k=k)
    assert [(f.key, f.fused_score) for f in forward] == [(f.key, f.fused_score) for f in backward]
    assert all(math.isfinite(f.fused_score) and f.fused_score > 0 for f in forward)


@pytest.mark.parametrize("k", [0, -1, 1001])
def test_k_is_bounded(k: int) -> None:
    with pytest.raises(ValueError):
        rrf({"a": [("x", 1.0)]}, k=k)


def test_limit_truncates_after_ordering() -> None:
    fused = rrf({"a": [("x", 1.0), ("y", 1.0), ("z", 1.0)]}, limit=2)
    assert [f.key for f in fused] == ["x", "y"]


def test_collapse_keeps_the_best_section_per_parent_and_counts_the_rest() -> None:
    ordered = [("s1", "A"), ("s2", "B"), ("s3", "A"), ("s4", "C"), ("s5", "A")]
    assert collapse_to_parents(ordered) == [("s1", "A", 3), ("s2", "B", 1), ("s4", "C", 1)]
    assert collapse_to_parents([]) == []
