"""Token-budgeted evidence assembly for the Context API.

Units, stated plainly: the budget is measured in **estimated tokens**, produced by
``estimate_tokens`` below. This is NOT any LLM's tokenizer and makes no claim about a specific
model's token count; it is a deterministic, deliberately conservative upper-bound heuristic:

* a run of ASCII word characters costs ``ceil(length / 2)`` (real English averages ~4 chars per
  token, identifiers/code ~2.5-3, so this over-counts);
* each ASCII punctuation or symbol character costs 1, each newline costs 1, spaces cost 0;
* every non-ASCII character costs its UTF-8 byte length (one token per byte, the worst case of a
  byte-level tokenizer), so CJK, emoji and combining marks can never be under-counted.

What counts against the budget: **the full serialized JSON of every evidence item** (all keys,
punctuation, numbers, timestamps and every variable-length string: title, text, citation label,
URL, source/document IDs, path, anchor, source version, rights status and attribution), measured
with the same estimator. Nothing is allowed a free ride: duplicated values (a title that also
appears inside the citation label, a source ID that also appears in the URL) are counted every time
they are emitted. The item's own ``estimated_tokens`` field is accounted at its 5-digit worst case,
so the stated cost is never below the estimate of the JSON actually returned. Response-level
constants (verification/handling/notice strings and the budget block itself) are not evidence and
are bounded by a separate serialized-byte cap. If an item's mandatory fields (everything except the
snippet) do not fit, the WHOLE item is skipped: citation identity is never truncated.
Summing over the items returned is the reported ``used``, and ``used <= limit`` always holds
(asserted; a violation raises).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from contextforge.retrieval.snippet import make_snippet

UNIT = "estimated_tokens"
MIN_TEXT_TOKENS = 8  # an item whose text would be shorter than this is skipped, not shown bare
COUNTS = "full serialized JSON of every evidence item, all fields, no deduplication"
ESTIMATOR = "ascii-word:ceil(len/2); punct+newline:1; non-ascii:utf8-bytes; space:0"

_RUN = re.compile(r"[A-Za-z0-9_]+|[^\sA-Za-z0-9_]|\n")


def estimate_tokens(text: str) -> int:
    total = 0
    for m in _RUN.finditer(text):
        tok = m.group()
        if tok == "\n":
            total += 1
        elif tok.isascii():
            total += (len(tok) + 1) // 2 if (tok[0].isalnum() or tok[0] == "_") else 1
        else:
            total += len(tok.encode("utf-8"))
    return total


@dataclass(frozen=True)
class BudgetedText:
    text: str
    truncated: bool
    tokens: int


@dataclass(frozen=True)
class BudgetAccount:
    limit: int
    used: int
    items_truncated: int
    items_omitted_for_budget: int  # VERIFIED items that did not fit (never a count of denials)


CostOf = Callable[
    [int, str], int
]  # (candidate index, snippet text) -> estimated tokens of its JSON


def plan_items(
    contents: list[str],
    *,
    query: str,
    budget: int,
    max_items: int,
    max_chars: int,
    cost_of: CostOf,
) -> tuple[list[tuple[int, BudgetedText, int]], BudgetAccount]:
    """Greedy, deterministic selection in rank order.

    ``cost_of(i, text)`` is the estimated token cost of the WHOLE item ``i`` carrying ``text``
    (the caller serializes it, so every emitted field is counted). An item whose mandatory part
    (``cost_of(i, "")``) plus a minimal snippet cannot fit is skipped whole, and later (smaller)
    items may still be placed. The snippet cap shrinks geometrically until the item fits.
    ``used`` never exceeds ``budget``.
    """
    remaining = budget
    chosen: list[tuple[int, BudgetedText, int]] = []
    truncated = omitted = 0
    for i, content in enumerate(contents):
        if len(chosen) >= max_items:
            omitted += 1  # verified, relevant, but beyond the requested item count
            continue
        if not content or remaining - cost_of(i, "") < MIN_TEXT_TOKENS:
            omitted += 1  # the mandatory citation/provenance alone does not fit
            continue
        cap = max(16, max_chars)
        placed = False
        while True:
            snippet = make_snippet(content, query, cap)
            cost = cost_of(i, snippet)
            if snippet and cost <= remaining:
                remaining -= cost
                truncated += int(snippet != content)
                chosen.append(
                    (i, BudgetedText(snippet, snippet != content, estimate_tokens(snippet)), cost)
                )
                placed = True
                break
            if cap <= 16:
                break
            cap = max(16, int(cap * 0.75))
        if not placed:
            omitted += 1
    used = budget - remaining
    if used > budget or remaining < 0:  # pragma: no cover - guarded by construction
        raise AssertionError("token budget exceeded")
    return chosen, BudgetAccount(budget, used, truncated, omitted)


def trim_to_bytes(
    items: list[object], size_of: Callable[[object], int], fixed_bytes: int, max_bytes: int
) -> int:
    """How many leading items fit in ``max_bytes`` of serialized response (monotone, bounded)."""
    total = fixed_bytes
    keep = 0
    for it in items:
        total += size_of(it) + 1
        if total > max_bytes:
            break
        keep += 1
    return keep
