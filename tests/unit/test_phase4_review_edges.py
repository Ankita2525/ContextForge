"""Codex Phase 4 review regressions: deterministic test fakes, not a live corpus."""

import json

import pytest

from contextforge.domain import RecordDraft
from contextforge.retrieval.context import estimate_tokens
from tests.unit.test_verified_api import ALICE, bearer, cand, make, rec


@pytest.mark.parametrize("stale_arm", ("lexical", "vector"))
def test_hybrid_scores_must_each_match_authority_version(stale_arm: str) -> None:
    row = rec(1, seq=2)
    client, backend, _ = make([row], semantic=True)
    backend.hits = [cand(row, version_seq=1 if stale_arm == "lexical" else 2)]
    backend.vector_hits = [cand(row, version_seq=1 if stale_arm == "vector" else 2)]
    response = client.get(
        "/v1/sandbox/search", params={"q": "deployment", "mode": "hybrid"}, headers=bearer(ALICE)
    )
    assert response.status_code == 200
    hits = response.json()["results"]
    assert len(hits) == 1  # the other arm has a current candidate
    ranking = hits[0]["ranking"]
    assert ranking[f"{stale_arm}_rank"] is None
    assert ranking[f"{stale_arm}_score"] is None


def test_context_budget_accounts_for_emitted_variable_length_metadata() -> None:
    row = rec(1)
    draft = RecordDraft.model_validate(
        {**row.draft.model_dump(), "attribution": "synthetic-annotation " * 200}
    )
    row = row.model_copy(update={"draft": draft, "content_hash": draft.content_hash()})
    client, _, _ = make([row])
    response = client.post(
        "/v1/sandbox/context",
        headers=bearer(ALICE),
        json={"query": "deployment", "mode": "bm25", "token_budget": 200, "max_items": 1},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["budget"]["used"] <= 200
    assert (
        sum(estimate_tokens(item["attribution"]) for item in body["evidence"])
        <= body["budget"]["used"]
    )


def test_unexpected_online_exception_cannot_echo_untrusted_text_or_tokens_to_logs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client, backend, _ = make([rec(1)])
    marker = "SYNTHETIC_UNTRUSTED_QUERY_CANARY"
    backend.raise_on_search = RuntimeError(f"{marker} {ALICE}")
    response = client.get("/v1/sandbox/search", params={"q": marker}, headers=bearer(ALICE))
    out = capsys.readouterr().err
    assert response.status_code == 500
    assert marker not in response.text and ALICE not in response.text
    assert marker not in out and ALICE not in out


def test_context_budget_five_digit_cost_covers_untruncated_boolean() -> None:
    row = rec(1)
    draft = RecordDraft.model_validate(
        {**row.draft.model_dump(), "attribution": "synthetic-annotation " * 1200}
    )
    row = row.model_copy(update={"draft": draft, "content_hash": draft.content_hash()})
    client, _, _ = make([row], context_max_budget_tokens=32000)
    response = client.post(
        "/v1/sandbox/context",
        headers=bearer(ALICE),
        json={"query": "deployment", "mode": "bm25", "token_budget": 32000, "max_items": 1},
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["evidence"]) == 1
    item = body["evidence"][0]
    assert not item["text_truncated"] and item["estimated_tokens"] >= 10000
    assert (
        estimate_tokens(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
        <= item["estimated_tokens"]
    )
    assert item["estimated_tokens"] == body["budget"]["used"] <= 32000
