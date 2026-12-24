"""Pure markdown -> bounded, clean, deterministic sections. No I/O.

Two upstream dialects are handled: ``mkdocs`` (FastAPI: ``{ #anchor }`` heading attributes,
``{* file *}`` code includes, ``///`` admonitions, ``=== "tab"``) and ``jekyll`` (OpenSearch:
YAML front matter, Liquid ``{% %}``/``{{ }}``, kramdown ``{: .note }``). Everything else is shared.

The upstream text is untrusted: it is cleaned (control/bidi characters, HTML comments, HTML tags,
e-mail addresses and secret-shaped strings), bounded, and never interpreted or executed. Code
fences are kept (identifiers and error messages are what developers search for) but headings
inside them are never treated as headings.

``CHUNKER_VERSION`` is part of every record's ``source_version``; change it whenever the output
for the same input would change, because the same version with different content is a conflict.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from contextforge.domain import clean_text, scrub_sensitive

CHUNKER_VERSION = 1

FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.{0,4000}?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
ATTR_ANCHOR = re.compile(r"\s*\{\s*#([A-Za-z0-9_.:-]{1,100})\s*\}\s*$")
KRAMDOWN_LINE = re.compile(r"^\s*\{:[^}]{0,200}\}\s*$")
KRAMDOWN_TRAILING = re.compile(r"\s*\{:[^}]{0,200}\}\s*$")
LIQUID = re.compile(r"\{%[^%]{0,500}%\}|\{\{[^}]{0,300}\}\}")
CODE_INCLUDE = re.compile(r"^\s*\{\*.{0,400}\*\}\s*$")
ADMONITION_OPEN = re.compile(r"^\s*///\s*[A-Za-z-]*\s*(?:\|\s*(.{0,200}?))?\s*$")
TAB_MARKER = re.compile(r'^\s*===\s+"[^"]{0,100}"\s*$')
TOC_LINE = re.compile(r"^\s*(?:\d+\.|[-*])\s+TOC\s*$", re.IGNORECASE)
IMAGE = re.compile(r"!\[([^\]]{0,200})\]\([^)]{0,500}\)")
LINK = re.compile(r"\[([^\]]{1,300})\]\([^)]{0,800}\)")
HTML_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]{0,30}(?:\s[^<>]{0,300})?/?>")
INLINE_MARKUP = re.compile(r"[`*]{1,3}")  # underscores stay: response_model is an identifier
SLUG_STRIP = re.compile(r"[^a-z0-9 _-]")


@dataclass(frozen=True)
class ChunkLimits:
    min_chars: int = 350  # a section shorter than this is merged into the next one
    max_chars: int = 1800  # a chunk longer than this is split at paragraph boundaries
    max_sections_per_page: int = 80
    page_max_chars: int = 120_000
    title_max_chars: int = 300


@dataclass(frozen=True)
class Chunk:
    anchor: str  # unique within the page; the first heading's anchor
    part: int  # 1 for the first part of a (possibly split) section
    heading_path: tuple[str, ...]  # (page title, first heading) for display and provenance
    title: str
    text: str


@dataclass
class ExtractedDoc:
    page_title: str
    chunks: list[Chunk] = field(default_factory=list)
    redactions: int = 0
    page_truncated: bool = False
    dropped_empty: int = 0
    sections_capped: bool = False


def slugify(text: str) -> str:
    s = SLUG_STRIP.sub("", text.lower()).strip().replace(" ", "-")
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s[:80] or "section"


def _plain_inline(text: str) -> str:
    """Remove inline markup from one line of prose (not used inside code fences)."""
    text = IMAGE.sub(lambda m: m.group(1), text)
    text = LINK.sub(lambda m: m.group(1), text)
    text = HTML_TAG.sub("", text)
    return html.unescape(text)


def _heading_text(raw: str) -> str:
    return " ".join(INLINE_MARKUP.sub("", _plain_inline(raw)).split())


@dataclass
class _Raw:
    level: int
    heading: str
    anchor: str
    lines: list[str] = field(default_factory=list)


def _split_front_matter(text: str) -> tuple[dict[str, str], str]:
    m = FRONT_MATTER.match(text)
    if not m:
        return {}, text
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip().isidentifier():
            meta[key.strip()] = value.strip().strip("'\"")
    return meta, text[m.end() :]


def _prepare_lines(body: str, flavor: str) -> list[tuple[str, bool]]:
    """Return ``(line, in_code)`` pairs with dialect directives removed."""
    out: list[tuple[str, bool]] = []
    fence: str | None = None
    for raw in body.split("\n"):
        m = FENCE.match(raw)
        if fence is None and m:
            fence = m.group(1)[0] * 3
            out.append((raw.rstrip(), True))
            continue
        if fence is not None:
            if m and m.group(1).startswith(fence):
                fence = None
            out.append((raw.rstrip(), True))
            continue
        line = raw
        if flavor == "mkdocs":
            if CODE_INCLUDE.match(line) or TAB_MARKER.match(line):
                continue
            adm = ADMONITION_OPEN.match(line)
            if adm:
                title = adm.group(1)
                if title:
                    out.append((title.strip(), False))
                continue
        else:
            if KRAMDOWN_LINE.match(line) or TOC_LINE.match(line):
                continue
            line = LIQUID.sub("", line)
            line = KRAMDOWN_TRAILING.sub("", line)
        out.append((line.rstrip(), False))
    return out


def _slug_unique(base: str, seen: dict[str, int]) -> str:
    n = seen.get(base, 0) + 1
    seen[base] = n
    return base if n == 1 else f"{base}-{n}"


def _split_parts(text: str, max_chars: int) -> list[str]:
    """Split at blank-line paragraph boundaries; a single oversized paragraph is cut by line."""
    if len(text) <= max_chars:
        return [text]
    paragraphs: list[str] = []
    buf: list[str] = []
    in_code = False
    for line in text.split("\n"):
        if FENCE.match(line):
            in_code = not in_code
        if not line.strip() and not in_code:
            if buf:
                paragraphs.append("\n".join(buf))
                buf = []
        else:
            buf.append(line)
    if buf:
        paragraphs.append("\n".join(buf))
    pieces: list[str] = []
    for para in paragraphs:
        if len(para) <= max_chars:
            pieces.append(para)
            continue
        cur = ""
        for line in para.split("\n"):
            while len(line) > max_chars:  # pathological single line
                if cur:
                    pieces.append(cur)
                    cur = ""
                pieces.append(line[:max_chars])
                line = line[max_chars:]
            if cur and len(cur) + 1 + len(line) > max_chars:
                pieces.append(cur)
                cur = line
            else:
                cur = f"{cur}\n{line}" if cur else line
        if cur:
            pieces.append(cur)
    parts: list[str] = []
    cur = ""
    for piece in pieces:
        if cur and len(cur) + 2 + len(piece) > max_chars:
            parts.append(cur)
            cur = piece
        else:
            cur = f"{cur}\n\n{piece}" if cur else piece
    if cur:
        parts.append(cur)
    return parts


def extract_sections(
    text: str, *, flavor: str, fallback_title: str, limits: ChunkLimits = ChunkLimits()
) -> ExtractedDoc:
    """Turn one markdown page into bounded chunks. Deterministic: same input, same output."""
    if flavor not in {"mkdocs", "jekyll"}:
        raise ValueError(f"unknown markdown flavor {flavor!r}")
    cleaned, truncated = clean_text(text, limits.page_max_chars)
    meta, body = _split_front_matter(cleaned)
    lines = _prepare_lines(body, flavor)

    raws: list[_Raw] = [_Raw(level=0, heading="", anchor="intro")]
    seen_anchor: dict[str, int] = {}
    page_title = ""
    for line, in_code in lines:
        m = None if in_code else HEADING.match(line)
        if m and len(m.group(1)) <= 3:
            level = len(m.group(1))
            raw_title = m.group(2)
            am = ATTR_ANCHOR.search(raw_title) if flavor == "mkdocs" else None
            raw_title = raw_title[: am.start()] if am else KRAMDOWN_TRAILING.sub("", raw_title)
            heading = _heading_text(raw_title)
            if not heading:
                continue
            if level == 1 and not page_title:
                page_title = heading
            base = am.group(1) if am else slugify(heading)
            raws.append(_Raw(level, heading, _slug_unique(base, seen_anchor)))
        else:
            raws[-1].lines.append(line if in_code else _plain_inline(line))
    page_title = (page_title or meta.get("title") or fallback_title)[: limits.title_max_chars]

    doc = ExtractedDoc(page_title=page_title, page_truncated=truncated)

    def body_text(r: _Raw) -> str:
        return "\n".join(r.lines).strip("\n").strip()

    pending: tuple[_Raw, list[str]] | None = None  # (first heading, accumulated text blocks)
    flushed: list[tuple[_Raw, str]] = []

    def pending_len() -> int:
        return sum(len(t) for t in pending[1]) if pending else 0

    for raw in raws:
        btxt = body_text(raw)
        block = (raw.heading + "\n" + btxt).strip() if raw.level and pending else btxt
        if raw.level == 0 and not btxt:
            continue
        if pending is not None and pending_len() >= limits.min_chars:
            flushed.append((pending[0], "\n\n".join(pending[1]).strip()))
            pending = None
        if pending is None:
            pending = (raw, [btxt])
        else:
            pending[1].append(block)
    if pending is not None:
        flushed.append((pending[0], "\n\n".join(pending[1]).strip()))

    for first, text_block in flushed:
        redacted, n = scrub_sensitive(text_block)
        doc.redactions += n
        if len(redacted.strip()) < 40:
            doc.dropped_empty += 1
            continue
        heading = first.heading or page_title
        crumbs = (page_title,) if heading == page_title else (page_title, heading)
        title = " › ".join(crumbs)  # noqa: RUF001 - deliberate breadcrumb separator[: limits.title_max_chars]
        for i, part in enumerate(_split_parts(redacted, limits.max_chars), start=1):
            if len(doc.chunks) >= limits.max_sections_per_page:
                doc.sections_capped = True
                return doc
            doc.chunks.append(Chunk(first.anchor, i, crumbs, title, part.strip()))
    return doc
