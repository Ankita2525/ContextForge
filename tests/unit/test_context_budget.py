"""Snippets and the token budget: bounded under hostile Unicode and very long text."""

from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from contextforge.retrieval.context import estimate_tokens, plan_items
from contextforge.retrieval.snippet import highlight_html, make_snippet, query_terms

TEXT = st.text(min_size=0, max_size=4000)  # includes every Unicode category incl. surrogates-free


def test_estimator_is_deterministic_and_conservative_by_construction() -> None:
    assert estimate_tokens("") == 0 and estimate_tokens("hello world") == 6  # 3 + 3
    assert estimate_tokens("a" * 100) == 50
    assert estimate_tokens("x\ny") == 3  # newline costs one
    assert estimate_tokens("日本語") == 9  # one token per UTF-8 byte
    assert estimate_tokens("😀") == 4
    assert estimate_tokens("a.b") == 3


FIXED = 30  # a stand-in for bounded structural overhead in these pure-planner tests


def cost_fn(items: list[tuple[str, str, str, str]]):  # type: ignore[no-untyped-def]
    def cost(i: int, text: str) -> int:
        title, label, url, _ = items[i]
        return (
            FIXED
            + estimate_tokens(title)
            + estimate_tokens(label)
            + estimate_tokens(url)
            + estimate_tokens(text)
        )

    return cost


@given(content=TEXT, query=st.text(max_size=80), budget=st.integers(0, 600))
@settings(max_examples=300, deadline=None)
def test_a_single_items_text_never_exceeds_what_the_budget_leaves(
    content: str, query: str, budget: int
) -> None:
    items = [("t", "l", "https://x.invalid/a", content)]
    chosen, acct = plan_items(
        [content], query=query, budget=budget, max_items=1, max_chars=1200, cost_of=cost_fn(items)
    )
    assert acct.used <= budget
    for _, fitted, cost in chosen:
        assert cost == cost_fn(items)(0, fitted.text) <= budget and len(fitted.text) <= 1200


@given(
    items=st.lists(
        st.tuples(st.text(max_size=60), st.text(max_size=60), st.text(max_size=80), TEXT),
        max_size=12,
    ),
    budget=st.integers(64, 3000),
    max_items=st.integers(1, 12),
)
@settings(max_examples=200, deadline=None)
def test_plan_never_exceeds_the_budget_and_accounts_exactly(
    items: list[tuple[str, str, str, str]], budget: int, max_items: int
) -> None:
    cost = cost_fn(items)
    chosen, acct = plan_items(
        [i[3] for i in items],
        query="alpha beta",
        budget=budget,
        max_items=max_items,
        max_chars=1200,
        cost_of=cost,
    )
    assert acct.used <= budget and acct.limit == budget
    assert acct.used == sum(c for _, _, c in chosen)
    assert len(chosen) <= max_items
    assert [i for i, _, _ in chosen] == sorted(i for i, _, _ in chosen)  # rank order preserved
    for i, fitted, c in chosen:
        assert c == cost(i, fitted.text)
    assert acct.items_omitted_for_budget == len(items) - len(chosen)


def test_a_huge_single_item_is_truncated_to_the_budget_not_dropped() -> None:
    body = ("word " * 50_000).strip()
    one = [("T", "L", "https://x.invalid/a", body)]
    chosen, acct = plan_items(
        [body], query="word", budget=200, max_items=3, max_chars=1200, cost_of=cost_fn(one)
    )
    assert len(chosen) == 1 and chosen[0][1] is not None and chosen[0][1].truncated
    assert acct.used <= 200 and acct.items_truncated == 1


def test_budget_exhausted_returns_nothing_rather_than_unfitted_text() -> None:
    one = [("T" * 500, "L", "https://x.invalid/a", "body " * 100)]
    chosen, acct = plan_items(
        ["body " * 100], query="body", budget=64, max_items=3, max_chars=1200, cost_of=cost_fn(one)
    )
    assert chosen == [] and acct.used == 0 and acct.items_omitted_for_budget == 1


def test_adversarial_unicode_cannot_beat_the_estimator() -> None:
    nasty = "‮​﻿" + "𝕳𝖊𝖑𝖑𝖔" * 400 + "́" * 500 + "日" * 800
    one = [("T", "L", "https://x.invalid/a", nasty)]
    chosen, acct = plan_items(
        [nasty], query="hello", budget=300, max_items=1, max_chars=1200, cost_of=cost_fn(one)
    )
    assert chosen and acct.used <= 300 and estimate_tokens(chosen[0][1].text) <= 300


# ---------------------------------------------------------------- snippets
def test_snippet_is_built_around_the_first_match_and_marks_are_escaped_html() -> None:
    content = "intro " * 80 + "the NEEDLE is here <script>alert(1)</script> & more " + "tail " * 80
    snip = make_snippet(content, "needle", 120)
    assert "NEEDLE" in snip and len(snip) <= 120 and snip.startswith("…") and snip.endswith("…")
    html = highlight_html(snip, "needle")
    assert "<mark>NEEDLE</mark>" in html
    assert "<script>" not in highlight_html(
        make_snippet(content, "script alert", 400), "script alert"
    )
    marked = highlight_html(make_snippet(content, "script", 400), "script")
    assert "&lt;<mark>script</mark>&gt;" in marked and "<script" not in marked


@given(content=TEXT, query=st.text(max_size=60), n=st.integers(1, 600))
@settings(max_examples=200, deadline=None)
def test_snippet_is_bounded_and_html_is_injection_safe(content: str, query: str, n: int) -> None:
    snip = make_snippet(content, query, n)
    assert len(snip) <= max(n, 0) or n < 3
    html = highlight_html(snip, query)
    stripped = html.replace("<mark>", "").replace("</mark>", "")
    assert "<" not in stripped and ">" not in stripped  # the only markup is our <mark>


def test_query_terms_are_bounded_and_deduplicated() -> None:
    assert query_terms("A a B b  cc cc " + " ".join(f"w{i}" for i in range(100)))[:3] == [
        "cc",
        "w0",
        "w1",
    ]
    assert len(query_terms(" ".join(f"term{i}" for i in range(100)))) == 12


def test_json_of_estimated_tokens_is_plain_ints() -> None:
    assert json.dumps({"n": estimate_tokens("ok go")}) == '{"n": 2}'
