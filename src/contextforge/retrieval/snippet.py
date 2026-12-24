"""Query-aware snippets built from AUTHORITY text (never from index highlights).

The index's own highlight/snippet fields are untrusted (a stale or tampered index could carry
text the caller may no longer see), so the snippet is recomputed here from the verified
authority row. Matching is plain case-insensitive token matching, not the engine's stemmer, so
highlight positions can differ from what the lexical arm matched; ranking is unaffected.
"""

from __future__ import annotations

import re

_WORD = re.compile(r"\w+", re.UNICODE)
MAX_TERMS = 12
ELLIPSIS = "…"


def query_terms(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for w in _WORD.findall(text.lower()):
        if len(w) >= 2:
            seen.setdefault(w)
        if len(seen) >= MAX_TERMS:
            break
    return list(seen)


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def _window(content: str, terms: list[str], max_chars: int) -> tuple[int, int]:
    """[start, end) of the best window: it begins a little before the first matching term."""
    if len(content) <= max_chars:
        return 0, len(content)
    first = -1
    if terms:
        m = re.search("|".join(re.escape(t) for t in terms), content, re.IGNORECASE)
        first = m.start() if m else -1
    start = 0 if first < 0 else max(0, first - max_chars // 4)
    if start:  # begin at a word boundary
        nl = content.find(" ", start)
        start = start if nl < 0 or nl - start > 24 else nl + 1
    end = min(len(content), start + max_chars)
    if end < len(content):  # end at a word boundary
        sp = content.rfind(" ", start, end)
        end = end if sp <= start + max_chars // 2 else sp
    return start, end


def make_snippet(content: str, query: str, max_chars: int) -> str:
    """Plain-text snippet (at most ``max_chars`` characters including ellipses)."""
    if max_chars <= 0 or not content:
        return ""
    body = max(1, max_chars - 2)  # reserve room for two ellipses
    start, end = _window(content, query_terms(query), body)
    text = content[start:end].strip()
    return (ELLIPSIS if start > 0 else "") + text + (ELLIPSIS if end < len(content) else "")


def highlight_html(snippet: str, query: str) -> str:
    """HTML-escape ``snippet``; the only markup produced is ``<mark>`` around matched terms."""
    terms = query_terms(query)
    if not terms:
        return _escape(snippet)
    rx = re.compile("|".join(re.escape(t) for t in terms), re.IGNORECASE)
    out: list[str] = []
    pos = 0
    for m in rx.finditer(snippet):
        out.append(_escape(snippet[pos : m.start()]))
        out.append("<mark>" + _escape(m.group(0)) + "</mark>")
        pos = m.end()
    out.append(_escape(snippet[pos:]))
    return "".join(out)
