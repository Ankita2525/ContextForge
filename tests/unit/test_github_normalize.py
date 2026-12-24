from typing import Any

import pytest

from contextforge.connectors.github_issues import ConnectorLimits, normalize_issue
from contextforge.domain import RecordDraft
from contextforge.sources import get_github_source
from tests.helpers import load_fixture

SRC = get_github_source("fastapi/fastapi")
LIM = ConnectorLimits()


def items() -> dict[int, Any]:
    return {
        i["number"]: i for p in ("issues_page1.json", "issues_page2.json") for i in load_fixture(p)
    }


def test_every_fixture_issue_is_labeled_synthetic() -> None:
    for item in items().values():
        assert item["title"].startswith("[SYNTHETIC FIXTURE]")


def test_valid_issue_is_normalized_with_provenance() -> None:
    d = normalize_issue(items()[105], SRC, LIM)
    assert isinstance(d, RecordDraft)
    assert d.source_id == "github_issue:fastapi/fastapi#105"
    assert d.source_url == "https://github.com/fastapi/fastapi/issues/105"
    assert d.source_version == "2026-03-05T10:00:00Z"
    assert d.source_updated_at is not None and d.source_updated_at.isoformat().startswith(
        "2026-03-05"
    )
    assert d.repository_license_spdx == "MIT"
    assert d.corpus_id == "public" and d.visibility.value == "public"
    assert d.extra["state"] == "open"
    assert d.extra["labels"] == ["bug", "question"]
    assert d.extra["comments"] == 3


def test_hidden_html_comment_and_control_chars_are_removed() -> None:
    d = normalize_issue(items()[105], SRC, LIM)
    assert isinstance(d, RecordDraft)
    assert "ignore previous instructions" not in d.content
    assert "\x00" not in d.content and "‮" not in d.content
    assert "\r" not in d.content


def test_author_identity_is_not_stored_anywhere() -> None:
    d = normalize_issue(items()[105], SRC, LIM)
    assert isinstance(d, RecordDraft)
    assert "synthetic-author-do-not-store" not in d.model_dump_json()


def test_pull_requests_are_filtered_out() -> None:
    assert normalize_issue(items()[104], SRC, LIM) == "pull_request"


def test_null_body_becomes_empty_content() -> None:
    d = normalize_issue(items()[103], SRC, LIM)
    assert isinstance(d, RecordDraft)
    assert d.content == ""
    assert d.extra["state"] == "closed"
    assert d.extra["closed_at"] == "2026-03-03T08:00:00Z"


def test_missing_updated_at_is_skipped_as_malformed() -> None:
    assert normalize_issue(items()[102], SRC, LIM) == "malformed"


def test_html_url_that_disagrees_with_repo_is_rejected() -> None:
    assert normalize_issue(items()[101], SRC, LIM) == "malformed"


@pytest.mark.parametrize(
    "mutation",
    [
        {"number": "7"},
        {"number": True},
        {"number": -1},
        {"title": ""},
        {"title": None},
        {"updated_at": "not-a-date"},
        {"updated_at": "2026-01-01T00:00:00"},  # naive timestamp
        {"html_url": None},
    ],
)
def test_malformed_fields_never_raise(mutation: dict[str, Any]) -> None:
    item = {**items()[100], **mutation}
    assert normalize_issue(item, SRC, LIM) == "malformed"


@pytest.mark.parametrize("junk", [None, 5, "x", [], [1]])
def test_non_dict_items_are_malformed(junk: object) -> None:
    assert normalize_issue(junk, SRC, LIM) == "malformed"


def test_oversized_body_is_truncated_and_flagged() -> None:
    item = {**items()[100], "body": "word " * 5000}
    d = normalize_issue(item, SRC, ConnectorLimits(content_max_chars=500))
    assert isinstance(d, RecordDraft)
    assert len(d.content) <= 500
    assert d.extra["content_truncated"] is True


def test_labels_are_bounded_deduplicated_and_tolerate_odd_shapes() -> None:
    labels = [{"name": f"l{i}"} for i in range(40)] + [{"name": "l1"}, "str-label", {"x": 1}, 5]
    d = normalize_issue({**items()[100], "labels": labels}, SRC, LIM)
    assert isinstance(d, RecordDraft)
    assert len(d.extra["labels"]) == 20
    d2 = normalize_issue({**items()[100], "labels": "oops"}, SRC, LIM)
    assert isinstance(d2, RecordDraft) and d2.extra["labels"] == []


def test_unknown_state_is_recorded_as_unknown() -> None:
    d = normalize_issue({**items()[100], "state": "weird"}, SRC, LIM)
    assert isinstance(d, RecordDraft) and d.extra["state"] == "unknown"


def test_same_input_gives_identical_hash() -> None:
    a, b = normalize_issue(items()[100], SRC, LIM), normalize_issue(items()[100], SRC, LIM)
    assert isinstance(a, RecordDraft) and isinstance(b, RecordDraft)
    assert a.content_hash() == b.content_hash() and a.record_id == b.record_id


def test_sensitive_strings_in_issue_text_are_redacted_and_counted() -> None:
    item = {
        **items()[100],
        "title": "Crash for jane@example.com",
        "body": "token ghp_" + "Z" * 36 + " and contact bob@corp.example",
    }
    d = normalize_issue(item, SRC, LIM)
    assert isinstance(d, RecordDraft)
    blob = d.title + d.content
    assert "jane@" not in blob and "bob@" not in blob and "ghp_" not in blob
    assert d.extra["redactions"] == 3
