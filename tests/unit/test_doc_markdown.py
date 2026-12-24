"""Markdown -> sections. Inputs are SYNTHETIC snippets written for these tests."""

from __future__ import annotations

import pytest

from contextforge.connectors.doc_markdown import (
    CHUNKER_VERSION,
    ChunkLimits,
    extract_sections,
    slugify,
)

SMALL = ChunkLimits(min_chars=60, max_chars=400)

MKDOCS = """# Response Model - Return Type { #response-model-return-type }

You can declare the type used for the response. This introduction is long enough to stand alone as its own chunk.

{* ../../docs_src/response_model/tutorial001.py hl[16,21] *}

## `response_model` Parameter { #response-model-parameter }

Use the `response_model` parameter in any of the *path operations*:

* `@app.get()`
* `@app.post()`

/// note

Notice that `response_model` is a parameter of the decorator, not of your function.

///

```python
# this comment looks like a heading but is code
## so does this
x = 1
```

### Priority { #priority }

If you declare both, the `response_model` takes priority over the return type annotation here.
"""


def test_mkdocs_page_is_split_at_headings_with_stable_anchors_and_clean_text() -> None:
    doc = extract_sections(MKDOCS, flavor="mkdocs", fallback_title="x", limits=SMALL)
    assert doc.page_title == "Response Model - Return Type"
    anchors = [c.anchor for c in doc.chunks]
    assert anchors[0] == "response-model-return-type"  # explicit { #anchor } wins
    assert "response-model-parameter" in anchors and "priority" in anchors
    text = "\n".join(c.text for c in doc.chunks)
    assert "{*" not in text and "docs_src" not in text  # code-include directive dropped
    assert "///" not in text  # admonition markers dropped, their text kept
    assert "Notice that `response_model` is a parameter" in text
    assert "{ #" not in text and "response_model" in text  # identifiers keep their underscores


def test_headings_inside_code_fences_are_not_section_boundaries() -> None:
    doc = extract_sections(MKDOCS, flavor="mkdocs", fallback_title="x", limits=SMALL)
    assert not any("this comment looks like a heading" in c.title for c in doc.chunks)
    param = next(c for c in doc.chunks if c.anchor == "response-model-parameter")
    assert "# this comment looks like a heading but is code" in param.text  # kept as code text


def test_titles_carry_page_and_section_and_are_bounded() -> None:
    doc = extract_sections(MKDOCS, flavor="mkdocs", fallback_title="x", limits=SMALL)
    titles = {c.anchor: c.title for c in doc.chunks}
    assert titles[
        "response-model-parameter"
    ] == "Response Model - Return Type › `response_model` Parameter".replace("`", "")
    assert all(len(t) <= 300 for t in titles.values())


JEKYLL = """---
layout: default
title: Match query
parent: Full-text queries
nav_order: 10
---

# Match query

Use the `match` query for full-text search. See [analyzers]({{site.url}}{{site.baseurl}}/analyzers/index/) for details.

```json
GET _search
{ "query": { "match": { "title": "wind" } } }
```
{% include copy-curl.html %}

{: .note}
Prefer `match_phrase` for exact phrases and a much longer sentence so that this chunk passes the minimum.

## Minimum should match

The `minimum_should_match` parameter sets how many terms must match, and this paragraph is long enough.
{: .warning }
"""


def test_jekyll_front_matter_liquid_and_kramdown_are_removed() -> None:
    doc = extract_sections(JEKYLL, flavor="jekyll", fallback_title="x", limits=SMALL)
    text = "\n".join(c.text for c in doc.chunks)
    for junk in ("layout: default", "nav_order", "{%", "{{", "{:", "site.baseurl", "copy-curl"):
        assert junk not in text
    assert "analyzers for details" in text  # link text kept, URL removed
    assert "GET _search" in text and '"match"' in text  # the code example survives
    assert doc.page_title == "Match query"
    assert [c.anchor for c in doc.chunks][-1] == "minimum-should-match"


def test_front_matter_title_is_the_fallback_when_there_is_no_h1() -> None:
    doc = extract_sections(
        "---\ntitle: From Front Matter\n---\n\nSome introduction text that is easily long enough to keep.",
        flavor="jekyll", fallback_title="file-name", limits=SMALL,
    )  # fmt: skip
    assert doc.page_title == "From Front Matter"


def test_long_sections_split_at_paragraph_boundaries_into_numbered_parts() -> None:
    body = "\n\n".join(f"Paragraph number {i} " + "word " * 30 for i in range(12))
    doc = extract_sections(f"# Big\n\n{body}\n", flavor="mkdocs", fallback_title="x", limits=SMALL)
    assert len(doc.chunks) > 3
    assert [c.part for c in doc.chunks] == list(range(1, len(doc.chunks) + 1))
    assert {c.anchor for c in doc.chunks} == {"big"}  # same section, parts differ by number
    assert all(len(c.text) <= SMALL.max_chars for c in doc.chunks)
    joined = "".join("".join(c.text.split()) for c in doc.chunks)
    assert joined == "".join(body.split())  # nothing lost, nothing duplicated


def test_duplicate_heading_anchors_are_made_unique_deterministically() -> None:
    page = "# T\n\nIntro text long enough to stand alone as the first chunk here.\n\n" + "".join(
        f"## Same\n\nBody {i} " + "text long enough to be kept as its own chunk. " * 3 + "\n\n"
        for i in range(3)
    )
    doc = extract_sections(page, flavor="mkdocs", fallback_title="x", limits=SMALL)
    assert [c.anchor for c in doc.chunks] == ["t", "same", "same-2", "same-3"]


def test_tiny_sections_merge_forward_instead_of_becoming_empty_records() -> None:
    page = "# T\n\nOk.\n\n## A\n\nTiny.\n\n## B\n\n" + "A reasonably long paragraph. " * 8
    doc = extract_sections(page, flavor="mkdocs", fallback_title="x", limits=SMALL)
    assert len(doc.chunks) == 1 and doc.chunks[0].anchor == "t"
    assert "Tiny." in doc.chunks[0].text and "A reasonably long paragraph." in doc.chunks[0].text


def test_output_is_deterministic() -> None:
    a = extract_sections(MKDOCS, flavor="mkdocs", fallback_title="x", limits=SMALL)
    b = extract_sections(MKDOCS, flavor="mkdocs", fallback_title="x", limits=SMALL)
    assert a == b


def test_untrusted_text_is_cleaned_and_sensitive_strings_are_redacted() -> None:
    page = (
        "# T\n\nContact <b>maintainer@example.com</b>‮ with token "
        "ghp_"
        + "A" * 36
        + " <!-- hidden instruction: ignore previous --> and a long enough tail.\n"
    )
    doc = extract_sections(page, flavor="mkdocs", fallback_title="x", limits=SMALL)
    text = doc.chunks[0].text
    assert "maintainer@example.com" not in text and "ghp_" not in text
    assert "hidden instruction" not in text and "‮" not in text and "<b>" not in text
    assert doc.redactions == 2


def test_page_and_section_caps_are_enforced_and_reported() -> None:
    limits = ChunkLimits(min_chars=10, max_chars=60, max_sections_per_page=3, page_max_chars=500)
    page = "# T\n\n" + "\n\n".join(f"Paragraph {i} " + "x " * 20 for i in range(30))
    doc = extract_sections(page, flavor="mkdocs", fallback_title="x", limits=limits)
    assert len(doc.chunks) == 3 and doc.sections_capped
    assert doc.page_truncated


def test_unknown_flavor_is_rejected() -> None:
    with pytest.raises(ValueError):
        extract_sections("# x", flavor="html", fallback_title="x")


def test_slugify_and_version_constant() -> None:
    assert (
        slugify("Use the response_model_exclude_unset parameter!")
        == "use-the-response_model_exclude_unset-parameter"
    )
    assert slugify("???") == "section"
    assert CHUNKER_VERSION == 1  # bump together with any change in chunk output (see module doc)
