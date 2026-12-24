"""The Context API contract (UNIT-TEST FAKE authority; real-datastore cases are in integration)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from contextforge.domain import Visibility
from tests.unit.test_verified_api import ALICE, bearer, cand, make, rec


def post(client, body, token=ALICE, **kw):  # type: ignore[no-untyped-def]
    return client.post(
        "/v1/sandbox/context", json=body, headers=bearer(token) if token else {}, **kw
    )


def test_response_is_structured_verified_evidence_with_budget_accounting() -> None:
    client, _, _ = make([rec(1, content="deployment rollback is a one command revert " * 5)])
    r = post(client, {"query": "deployment rollback", "mode": "bm25", "token_budget": 500})
    assert r.status_code == 200
    b = r.json()
    assert b["schema_version"] == "context/1" and b["scope"] == "sandbox"
    assert b["verification"]["status"] == "verified" and b["degraded"] is None
    assert b["handling"].startswith("untrusted_data")
    budget = b["budget"]
    assert budget["unit"] == "estimated_tokens" and budget["limit"] == 500
    assert budget["used"] == sum(e["estimated_tokens"] for e in b["evidence"]) <= 500
    assert budget["remaining"] == 500 - budget["used"]
    e = b["evidence"][0]
    assert e["citation"]["synthetic"] is True and e["citation"]["label"].startswith(
        "[synthetic sandbox]"
    )
    assert e["citation"]["url"].startswith("https://sandbox.contextforge.invalid/")
    assert e["freshness"]["verified_at"] == b["verification"]["verified_at"]
    assert "semantics" not in e["freshness"] and b["freshness_semantics"]  # stated once
    assert e["version_seq"] == 1 and e["text"]
    assert set(e) >= {"rank", "title", "text", "text_truncated", "citation", "ranking", "freshness"}
    # no raw vectors, no index fields, no hidden metadata
    blob = json.dumps(b)
    for word in ("embedding", "acl_principals", "content_hash", "record_id", "INDEX-SNIPPET"):
        assert word not in blob


def test_budget_is_never_exceeded_and_long_text_is_truncated_at_a_boundary() -> None:
    long = "alpha beta gamma delta " * 2000
    client, _, _ = make([rec(i, content=long) for i in (1, 2, 3)])
    for budget in (64, 100, 300, 1000, 8000):
        b = post(
            client, {"query": "alpha", "mode": "bm25", "max_items": 3, "token_budget": budget}
        ).json()
        assert b["budget"]["used"] <= budget
        for e in b["evidence"]:
            assert e["text_truncated"] is True and len(e["text"]) < len(long)
            assert e["text"].endswith("…") and not e["text"].endswith(
                " …"
            )  # trimmed, not mid-token


def test_items_that_cannot_fit_are_omitted_and_counted_without_leaking() -> None:
    client, _, _ = make([rec(i, content="alpha " * 400) for i in (1, 2, 3, 4)])
    b = post(client, {"query": "alpha", "mode": "bm25", "max_items": 4, "token_budget": 140}).json()
    assert len(b["evidence"]) < 4 and b["incomplete"] is True
    assert b["budget"]["items_omitted_for_budget"] == 4 - len(b["evidence"])


def test_unicode_and_hostile_text_cannot_exceed_the_budget_or_the_byte_cap() -> None:
    nasty = ("𝕳" * 300 + "日本語" * 300 + "́" * 200 + "‮" + "<b>x</b>") * 6
    client, _, _ = make([rec(i, content=nasty) for i in (1, 2, 3)], context_max_response_bytes=4096)
    r = post(client, {"query": "x", "mode": "bm25", "max_items": 3, "token_budget": 4000})
    assert r.status_code == 200 and len(r.content) <= 4096
    assert r.json()["budget"]["used"] <= 4000


def test_serialized_byte_cap_drops_trailing_items_and_refunds_their_tokens() -> None:
    client, _, _ = make(
        [rec(i, content="word " * 300) for i in (1, 2, 3, 4, 5)], context_max_response_bytes=4096
    )
    r = post(client, {"query": "word", "mode": "bm25", "max_items": 5, "token_budget": 8000})
    b = r.json()
    assert len(r.content) <= 4096 and len(b["evidence"]) < 5 and b["incomplete"] is True
    assert b["budget"]["used"] == sum(e["estimated_tokens"] for e in b["evidence"])


@pytest.mark.parametrize(
    "body",
    [
        {}, {"query": ""}, {"query": "   "}, {"query": "x" * 5000},
        {"query": "x", "max_items": 0}, {"query": "x", "max_items": 999},
        {"query": "x", "token_budget": 10}, {"query": "x", "token_budget": 10**9},
        {"query": "x", "mode": "bm25_ident"}, {"query": "x", "mode": "nonsense"},
        {"query": "x", "tenant_id": "globex"}, {"query": "x", "corpus_id": "public"},
        {"query": "x", "groups": ["admin"]}, {"query": "x", "principal": "root"},
        {"query": "x", "role": "admin"},
    ],
)  # fmt: skip
def test_invalid_bodies_and_forged_identity_fields_are_422_without_calling_anything(
    body: dict,
) -> None:
    client, backend, auth = make([rec(1)])
    r = post(client, body)
    assert r.status_code == 422 and set(r.json()["error"]) == {"code", "message", "request_id"}
    assert backend.queries == [] and auth.verified == []


def test_oversized_body_is_rejected_before_parsing() -> None:
    client, backend, _ = make([rec(1)])
    r = post(client, {"query": "x" * 20000})
    assert r.status_code == 413 and backend.queries == []


def test_sandbox_context_requires_a_session_and_public_context_never_reads_one() -> None:
    client, backend, auth = make([rec(1)])
    assert post(client, {"query": "x", "mode": "bm25"}, token=None).status_code == 401
    assert backend.queries == []
    r = client.post(
        "/v1/public/context", json={"query": "x", "mode": "bm25"}, headers=bearer(ALICE)
    )
    assert r.status_code == 200 and r.json()["scope"] == "public" and auth.resolved == []


def test_hidden_documents_never_consume_budget_or_appear_in_counts() -> None:
    hidden = [
        rec(i, vis=Visibility.RESTRICTED, acl=("group:finance",), content="alpha " * 100)
        for i in (1, 2, 3)
    ]
    shown = rec(4, content="alpha visible")
    client, _, _ = make([*hidden, shown])
    b = post(client, {"query": "alpha", "mode": "bm25", "token_budget": 1000}).json()
    assert [e["citation"]["source_id"][-1] for e in b["evidence"]] == ["4"]
    assert b["budget"]["items_omitted_for_budget"] == 0 and b["incomplete"] is False


def test_semantic_unavailable_is_explicit_or_labelled_never_silent() -> None:
    client, _, _ = make([rec(1)])  # no embedder; default mode is hybrid
    r = post(client, {"query": "deployment"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "semantic_unavailable"
    ok = post(client, {"query": "deployment", "allow_degraded": True}).json()
    assert ok["mode_requested"] == "hybrid" and ok["mode_served"] == "bm25"
    assert ok["degraded"]["reason"] == "embedder_unavailable"


def test_index_supplied_text_is_never_the_evidence() -> None:
    r1 = rec(1, content="the authoritative body about rollback")
    client, _, _ = make([r1], hits=[cand(r1, snippet_html="STALE-INDEX-TEXT", title="STALE-TITLE")])
    b = post(client, {"query": "rollback", "mode": "bm25"}).json()
    assert "STALE" not in json.dumps(b) and b["evidence"][0]["text"].startswith("the authoritative")


# ================================================================ Phase 4 fix pass: budget
import json as _json  # noqa: E402

from contextforge.domain import RecordDraft  # noqa: E402
from contextforge.retrieval.context import estimate_tokens  # noqa: E402
from tests.unit.test_verified_api import StoredRecord  # noqa: E402


def with_fields(row: StoredRecord, **over: Any) -> StoredRecord:
    extra = over.pop("extra", None)
    d = RecordDraft.model_validate(
        {**row.draft.model_dump(), **over, **({"extra": extra} if extra else {})}
    )
    return row.model_copy(update={"draft": d, "content_hash": d.content_hash()})


def compact(item: dict) -> str:  # type: ignore[type-arg]
    return _json.dumps(item, separators=(",", ":"), ensure_ascii=False)


def check_accounting(b: dict, limit: int) -> None:  # type: ignore[type-arg]
    used = 0
    for e in b["evidence"]:
        assert estimate_tokens(compact(e)) <= e["estimated_tokens"]  # the whole JSON, as returned
        used += e["estimated_tokens"]
    assert used == b["budget"]["used"] <= limit
    assert b["budget"]["remaining"] == limit - used


@pytest.mark.parametrize("field", ["attribution", "title", "source_version"])
def test_oversized_provenance_skips_the_whole_item_and_never_exceeds_the_budget(field: str) -> None:
    big = "synthetic-annotation " * 200
    row = with_fields(rec(1), **{field: big[:1000] if field == "title" else big})
    client, _, _ = make([row, rec(2)])
    b = post(
        client, {"query": "deployment", "mode": "bm25", "token_budget": 200, "max_items": 2}
    ).json()
    check_accounting(b, 200)
    ids = [e["citation"]["source_id"] for e in b["evidence"]]
    assert row.draft.source_id not in ids  # skipped whole, never truncated into a wrong citation
    assert b["incomplete"] is True and b["budget"]["items_omitted_for_budget"] >= 1


def test_every_emitted_string_is_counted_including_ids_paths_and_rights() -> None:
    row = with_fields(
        rec(1), extra={"path": "docs/" + "deep/" * 60 + "p.md", "anchor": "a" * 300,
                       "parent_id": "doc:" + "x" * 400, "rights_status": "r" * 200},
    )  # fmt: skip
    client, _, _ = make([row])
    big = post(client, {"query": "deployment", "mode": "bm25", "token_budget": 8000}).json()
    check_accounting(big, 8000)
    e = big["evidence"][0]
    floor = sum(
        estimate_tokens(v)
        for v in (e["citation"]["path"], e["citation"]["anchor"], e["citation"]["document_id"], e["rights_status"], e["attribution"], e["source_version"], e["title"], e["citation"]["label"], e["citation"]["url"], e["citation"]["source_id"], e["text"])
    )  # fmt: skip
    assert e["estimated_tokens"] >= floor  # duplicates (title in label) counted every time
    tight = post(client, {"query": "deployment", "mode": "bm25", "token_budget": floor - 50}).json()
    assert tight["evidence"] == [] and tight["budget"]["items_omitted_for_budget"] == 1


def test_citation_identity_is_never_altered_by_truncation() -> None:
    long = "alpha beta gamma " * 3000
    row = with_fields(rec(1), content=long)
    client, _, _ = make([row])
    b = post(client, {"query": "alpha", "mode": "bm25", "token_budget": 700}).json()
    check_accounting(b, 700)
    (e,) = b["evidence"]
    assert e["text_truncated"] is True and e["citation"]["source_id"] == row.draft.source_id
    assert e["citation"]["url"] == row.draft.source_url and e["title"] == row.draft.title
    assert e["attribution"] == row.draft.attribution


def test_unicode_provenance_is_accounted_conservatively_and_stays_valid() -> None:
    nasty = "日本語𝕳" * 40 + "‮́"
    row = with_fields(rec(1), attribution=nasty[:200], title=nasty[:100])
    client, _, _ = make([row, rec(2)])
    for budget in (150, 600, 3000):
        b = post(
            client, {"query": "deployment", "mode": "bm25", "token_budget": budget, "max_items": 2}
        ).json()
        check_accounting(b, budget)


def test_byte_cap_and_budget_stay_consistent_after_dropping_items() -> None:
    client, _, _ = make(
        [rec(i, content="word " * 300) for i in range(1, 6)], context_max_response_bytes=4096
    )
    r = post(client, {"query": "word", "mode": "bm25", "max_items": 5, "token_budget": 8000})
    b = r.json()
    assert len(r.content) <= 4096 and b["incomplete"] is True
    check_accounting(b, 8000)
