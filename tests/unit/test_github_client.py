"""Connector behavior against the SYNTHETIC GitHub fake (no network)."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest

from contextforge.connectors.github_issues import ConnectorLimits as L
from contextforge.connectors.github_issues import (
    GitHubError,
    GitHubIssuesClient,
    RateLimited,
    run_issues_sync,
)
from contextforge.sources import get_github_source
from tests.helpers import API, FakeGitHub, serve_feed, synthetic_issue

SRC = get_github_source("fastapi/fastapi")
NOW = 1_999_999_000.0  # just before FakeGitHub.reset


def run(
    gh: FakeGitHub,
    limits: L | None = None,
    checkpoint: dict[str, Any] | None = None,
    token: str | None = None,
    sleeps: list[float] | None = None,
):
    limits = limits or L()
    sleeps = sleeps if sleeps is not None else []
    with GitHubIssuesClient(
        base_url=API,
        limits=limits,
        token=token,
        transport=gh.transport(),
        sleep=sleeps.append,
        clock=lambda: NOW,
    ) as client:
        return run_issues_sync(client, SRC, limits, checkpoint)


def test_bootstrap_paginates_filters_prs_and_sets_checkpoint() -> None:
    gh = FakeGitHub()
    r = run(gh)
    assert (r.mode, r.status, r.complete) == ("bootstrap", "ok", True)
    assert [d.source_id.split("#")[1] for d in r.drafts] == ["105", "103", "100", "99"]
    assert r.stats.pages == 2
    assert r.stats.pull_requests_skipped == 1
    assert r.stats.malformed_skipped == 2
    assert r.next_checkpoint is not None and r.next_checkpoint["since"] == "2026-03-05T10:00:00Z"
    params = gh.issue_requests()[0].url.params
    assert params["direction"] == "desc" and params["state"] == "all" and "since" not in params


def test_license_is_verified_live_and_mismatch_fails_closed() -> None:
    gh = FakeGitHub()
    gh.repo["license"]["spdx_id"] = "GPL-3.0"
    r = run(gh)
    assert r.status == "failed" and "license" in (r.error or "")
    assert r.drafts == [] and gh.issue_requests() == []


@pytest.mark.parametrize(
    "mutation", [{"private": True}, {"full_name": "someone/else"}, {"has_issues": False}]
)
def test_repository_checks_fail_closed(mutation: dict[str, Any]) -> None:
    gh = FakeGitHub()
    gh.repo.update(mutation)
    r = run(gh)
    assert r.status == "failed" and r.drafts == [] and r.next_checkpoint is None


def test_issue_cap_trims_and_bootstrap_scope_counts_as_complete() -> None:
    r = run(FakeGitHub(), L(max_issues=2))
    assert len(r.drafts) == 2
    assert r.status == "ok" and r.complete  # "newest N" is the defined bootstrap scope
    assert r.next_checkpoint is not None


def test_bootstrap_page_budget_defines_scope_and_records_how_far_back_it_reaches() -> None:
    r = run(FakeGitHub(), L(max_pages=1))
    assert r.status == "ok" and r.complete and r.stopped_by == "page_limit"
    assert len(r.drafts) == 2  # page 1 only: #105 and #103 (PR and malformed items skipped)
    assert r.next_checkpoint is not None
    assert r.next_checkpoint["since"] == "2026-03-05T10:00:00Z"
    # Explicitly labelled newest-window snapshot: not a full history, no resume cursor.
    assert r.next_checkpoint["bootstrap"] == {
        "scope": "newest_window",
        "stopped_by": "page_limit",
        "history_complete": False,
        "oldest_updated_at": "2026-03-02T08:00:00Z",
    }
    assert "resume" not in r.next_checkpoint


def test_bootstrap_that_reads_the_whole_listing_is_labelled_history_complete() -> None:
    r = run(FakeGitHub())
    assert r.next_checkpoint is not None
    assert r.next_checkpoint["bootstrap"]["history_complete"] is True
    assert r.next_checkpoint["bootstrap"]["stopped_by"] == "exhausted"


def test_incremental_page_limit_is_partial_keeps_watermark_and_sets_resume_cursor() -> None:
    gh = FakeGitHub()
    gh.pages = [list(reversed(gh.pages[1])), list(reversed(gh.pages[0]))]  # ascending
    r = run(gh, L(max_pages=1), checkpoint={"since": "2026-01-01T00:00:00Z"})
    assert r.status == "partial" and not r.complete and r.stopped_by == "page_limit"
    assert [d.source_id.split("#")[1] for d in r.drafts] == ["99", "100"]
    # The completed-listing watermark must NOT move on an incomplete scan.
    assert r.next_checkpoint == {
        "since": "2026-01-01T00:00:00Z",
        "resume": {"after": "2026-03-01T07:00:00Z"},
    }


def test_rate_limited_bootstrap_does_not_set_a_checkpoint() -> None:
    gh = FakeGitHub()
    gh.responder = lambda req: (
        httpx.Response(
            403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(NOW + 3000))}
        )
        if req.url.path.endswith("/issues")
        else None
    )
    r = run(gh, L(max_rate_limit_wait_s=30))
    assert (
        r.status == "rate_limited" and r.next_checkpoint is None and r.stopped_by == "rate_limited"
    )


def test_incremental_uses_since_ascending_and_advances_checkpoint() -> None:
    gh = FakeGitHub()
    r = run(gh, checkpoint={"since": "2026-02-01T00:00:00Z"})
    assert r.mode == "incremental"
    params = gh.issue_requests()[0].url.params
    assert params["since"] == "2026-02-01T00:00:00Z" and params["direction"] == "asc"
    assert r.next_checkpoint is not None and r.next_checkpoint["since"] == "2026-03-05T10:00:00Z"


def test_incremental_checkpoint_keeps_the_bootstrap_window_provenance() -> None:
    window = {"stopped_by": "page_limit", "oldest_updated_at": "2026-01-12T00:00:00Z"}
    r = run(FakeGitHub(), checkpoint={"since": "2026-02-01T00:00:00Z", "bootstrap": window})
    assert r.next_checkpoint is not None and r.next_checkpoint["bootstrap"] == window


def test_incremental_cap_gives_partial_with_cursor_not_past_the_first_unhandled_issue() -> None:
    gh = FakeGitHub()
    # Ascending feed so the cap trims the *newest* items; arrange pages oldest -> newest.
    gh.pages = [list(reversed(gh.pages[1])), list(reversed(gh.pages[0]))]
    r = run(gh, L(max_issues=2), checkpoint={"since": "2026-01-01T00:00:00Z"})
    assert r.status == "partial" and not r.complete
    assert [d.source_id.split("#")[1] for d in r.drafts] == ["99", "100"]
    assert r.next_checkpoint is not None
    assert r.next_checkpoint["since"] == "2026-01-01T00:00:00Z"
    # #103 (03-03) is the first refused issue; everything strictly before it was handled, so the
    # cursor is its timestamp (inclusive resume re-fetches it) and never passes it.
    assert r.next_checkpoint["resume"]["after"] == "2026-03-03T08:00:00Z"


def test_conditional_request_304_means_no_work_and_no_checkpoint_change() -> None:
    gh = FakeGitHub()
    first = run(gh, checkpoint={"since": "2026-02-01T00:00:00Z"})
    cp = first.next_checkpoint
    assert cp is not None and cp["etag"]["value"] == gh.etag
    gh.requests.clear()
    # Re-run with the same `since` (as after an unchanged feed): etag must be sent.
    again = run(gh, checkpoint={"since": "2026-02-01T00:00:00Z", "etag": cp["etag"]})
    assert gh.issue_requests()[0].headers["if-none-match"] == gh.etag
    assert again.stats.not_modified and again.complete and again.drafts == []
    assert again.next_checkpoint is None


def test_etag_for_a_different_request_is_not_reused() -> None:
    gh = FakeGitHub()
    cp = {"since": "2026-02-02T00:00:00Z", "etag": {"key": "stale-key", "value": gh.etag}}
    run(gh, checkpoint=cp)
    assert "if-none-match" not in gh.issue_requests()[0].headers


def test_rate_limit_low_budget_with_long_reset_stops_without_checkpoint() -> None:
    gh = FakeGitHub()
    gh.remaining = 5  # at the reserve; reset is far away
    sleeps: list[float] = []
    r = run(gh, L(rate_limit_reserve=5, max_rate_limit_wait_s=60), sleeps=sleeps)
    assert r.status == "rate_limited" and not r.complete
    assert r.next_checkpoint is None and sleeps == []


def test_rate_limit_short_wait_sleeps_then_continues() -> None:
    gh = FakeGitHub()
    gh.remaining = 5
    gh.reset = NOW + 10
    sleeps: list[float] = []
    r = run(gh, L(rate_limit_reserve=5, max_rate_limit_wait_s=60), sleeps=sleeps)
    assert r.status == "ok" and sleeps and 10 <= sleeps[0] <= 12


def test_403_with_retry_after_is_honored_then_succeeds() -> None:
    gh = FakeGitHub()
    calls = {"n": 0}

    def responder(req: httpx.Request) -> httpx.Response | None:
        if req.url.path.endswith("/issues") and calls["n"] == 0:
            calls["n"] += 1
            return httpx.Response(403, headers={"retry-after": "7"})
        return None

    gh.responder = responder
    sleeps: list[float] = []
    r = run(gh, sleeps=sleeps)
    assert r.status == "ok" and sleeps == [8.0]


def test_403_without_rate_limit_signal_is_not_retried() -> None:
    gh = FakeGitHub()
    gh.responder = lambda req: (
        httpx.Response(403, headers={"x-ratelimit-remaining": "40"})
        if req.url.path.endswith("/issues")
        else None
    )
    r = run(gh)
    assert r.status == "failed" and len(gh.issue_requests()) == 1


def test_exhausted_primary_limit_beyond_wait_budget_reports_rate_limited() -> None:
    gh = FakeGitHub()
    gh.responder = lambda req: httpx.Response(
        403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(NOW + 3000))}
    )
    r = run(gh, L(max_rate_limit_wait_s=30))
    assert r.status == "rate_limited" and r.next_checkpoint is None


def test_server_errors_are_retried_with_backoff_then_succeed() -> None:
    gh = FakeGitHub()
    seen = {"n": 0}

    def responder(req: httpx.Request) -> httpx.Response | None:
        if req.url.path.endswith("/issues") and seen["n"] < 2:
            seen["n"] += 1
            return httpx.Response(502)
        return None

    gh.responder = responder
    sleeps: list[float] = []
    r = run(gh, L(max_retries=3), sleeps=sleeps)
    assert r.status == "ok" and len(sleeps) == 2 and sleeps[0] < sleeps[1]


def test_persistent_server_errors_fail_after_bounded_retries() -> None:
    gh = FakeGitHub()
    gh.responder = lambda req: httpx.Response(503) if req.url.path.endswith("/issues") else None
    r = run(gh, L(max_retries=2))
    assert r.status == "failed" and len(gh.issue_requests()) == 3
    assert r.next_checkpoint is None


def test_network_timeouts_are_retried_then_fail() -> None:
    gh = FakeGitHub()

    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("t", request=req)

    gh.responder = boom
    r = run(gh, L(max_retries=2))
    assert r.status == "failed" and "network failure" in (r.error or "")
    assert len(gh.requests) == 3


def test_404_is_a_failure_never_a_deletion_signal() -> None:
    gh = FakeGitHub()
    gh.responder = lambda req: httpx.Response(404) if req.url.path.endswith("/issues") else None
    r = run(gh, checkpoint={"since": "2026-02-01T00:00:00Z"})
    assert r.status == "failed" and r.drafts == [] and r.next_checkpoint is None


def test_redirect_is_not_followed() -> None:
    gh = FakeGitHub()
    gh.repo_status = 301
    r = run(gh)
    assert r.status == "failed" and "moved" in (r.error or "")
    assert len(gh.requests) == 1


PRIOR = {"since": "2026-01-01T00:00:00Z"}


def _ascending(gh: FakeGitHub) -> None:
    gh.pages = [list(reversed(gh.pages[1])), list(reversed(gh.pages[0]))]


def _fail_page(gh: FakeGitHub, page: str, response: httpx.Response) -> None:
    gh.responder = lambda req: (
        response
        if req.url.path.endswith("/issues") and req.url.params.get("page") == page
        else None
    )


def test_mid_run_5xx_keeps_the_committed_checkpoint_even_after_a_fetched_page() -> None:
    gh = FakeGitHub()
    _ascending(gh)
    _fail_page(gh, "2", httpx.Response(500))
    r = run(gh, L(max_retries=0), checkpoint=dict(PRIOR))
    assert r.status == "failed" and r.stopped_by == "failed" and not r.complete
    # Page 1 was fetched and normalized (the caller may apply it; replay is idempotent) ...
    assert [d.source_id.split("#")[1] for d in r.drafts] == ["99", "100"]
    # ... but no new checkpoint is produced: the committed one stays as it was.
    assert r.next_checkpoint is None


def test_mid_run_rate_limit_keeps_the_committed_checkpoint_even_after_a_fetched_page() -> None:
    gh = FakeGitHub()
    _ascending(gh)
    limited = httpx.Response(
        403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(NOW + 3000))}
    )
    _fail_page(gh, "2", limited)
    r = run(gh, L(max_rate_limit_wait_s=30), checkpoint=dict(PRIOR))
    assert r.status == "rate_limited" and r.stopped_by == "rate_limited" and not r.complete
    assert len(r.drafts) == 2
    assert r.next_checkpoint is None


def test_mid_run_failure_of_a_resumed_scan_keeps_cursor_and_watermark() -> None:
    gh = FakeGitHub()
    _ascending(gh)
    _fail_page(gh, "2", httpx.Response(503))
    prior = {"since": "2026-01-01T00:00:00Z", "resume": {"after": "2026-02-01T00:00:00Z"}}
    r = run(gh, L(max_retries=0), checkpoint=prior)
    assert r.status == "failed" and r.next_checkpoint is None  # caller persists `prior` unchanged


def test_mid_run_failure_in_bootstrap_sets_no_checkpoint() -> None:
    gh = FakeGitHub()
    _fail_page(gh, "2", httpx.Response(502))
    r = run(gh, L(max_retries=0))
    assert r.mode == "bootstrap" and r.status == "failed" and r.next_checkpoint is None
    assert len(r.drafts) == 2  # fetched page 1, still not a committed scope


def test_invalid_stored_checkpoint_fails_safely_before_any_listing() -> None:
    for bad in (
        {"since": "not-a-time"},
        {"since": "2026-01-01T00:00:00Z", "resume": {"after": "garbage"}},
        {"since": "2026-03-01T00:00:00Z", "resume": {"after": "2026-01-01T00:00:00Z"}},  # < since
    ):
        gh = FakeGitHub()
        r = run(gh, checkpoint=bad)
        assert r.status == "failed" and r.next_checkpoint is None
        assert gh.issue_requests() == []


T = [f"2026-02-0{d}T00:00:00Z" for d in range(1, 10)]


def test_resume_cursor_is_used_inclusively_and_completion_clears_it() -> None:
    gh = FakeGitHub()
    feed = [synthetic_issue(n, T[n]) for n in (1, 2, 3, 4, 5)]  # n=1..5 at T[1]..T[5]
    serve_feed(gh, feed, per_page=2)
    # Run 1: one page only -> partial, cursor at the newest handled item (#2).
    r1 = run(gh, L(per_page=2, max_pages=1), checkpoint={"since": T[0]})
    assert r1.status == "partial"
    assert [d.source_id.split("#")[1] for d in r1.drafts] == ["1", "2"]
    assert r1.next_checkpoint == {"since": T[0], "resume": {"after": T[2]}}
    # Run 2 asks GitHub for `since` = cursor (inclusive): #2 is re-fetched, #3 and #4 are new.
    r2 = run(gh, L(per_page=2, max_pages=1), checkpoint=r1.next_checkpoint)
    assert gh.issue_requests()[-1].url.params["since"] == T[2]
    assert [d.source_id.split("#")[1] for d in r2.drafts] == ["2", "3"]
    assert r2.next_checkpoint == {"since": T[0], "resume": {"after": T[3]}}
    # Run 3 with a generous budget reaches the end: watermark advances, cursor disappears.
    r3 = run(gh, L(per_page=2, max_pages=5), checkpoint=r2.next_checkpoint)
    assert r3.status == "ok" and r3.complete and r3.stopped_by == "exhausted"
    assert [d.source_id.split("#")[1] for d in r3.drafts] == ["3", "4", "5"]
    assert r3.next_checkpoint is not None
    assert r3.next_checkpoint["since"] == T[5] and "resume" not in r3.next_checkpoint


def test_equal_timestamp_records_are_never_skipped_across_a_bounded_continuation() -> None:
    gh = FakeGitHub()
    # #2/#3 share T2 and #4/#5 share T3, so the cap of 2 lands *between* equal-time siblings.
    feed = [
        synthetic_issue(1, T[1]),
        synthetic_issue(2, T[2]),
        synthetic_issue(3, T[2]),
        synthetic_issue(4, T[3]),
        synthetic_issue(5, T[3]),
        synthetic_issue(6, T[4]),
    ]
    serve_feed(gh, feed, per_page=100)
    handled: list[list[str]] = []
    cp: dict[str, Any] = {"since": T[0]}
    for _ in range(6):
        r = run(gh, L(per_page=100, max_issues=2), checkpoint=cp)
        handled.append([d.source_id.split("#")[1] for d in r.drafts])
        assert r.next_checkpoint is not None, r.error
        if r.status == "partial":
            assert r.next_checkpoint["since"] == T[0]  # watermark frozen while incomplete
        cp = r.next_checkpoint
        if r.complete:
            break
    assert r.complete, "continuation never converged"
    # #3 only appears in the second run: a cursor that skipped past T2 would have lost it.
    assert handled == [["1", "2"], ["2", "3"], ["4", "5"], ["6"]]
    assert {n for run_ in handled for n in run_} == {"1", "2", "3", "4", "5", "6"}
    assert cp == {"since": T[4], "replay_from": T[0]}  # next run replays from the old watermark


def test_scan_that_cannot_progress_fails_safely_instead_of_repeating_forever() -> None:
    gh = FakeGitHub()
    feed = [synthetic_issue(n, T[1]) for n in (1, 2, 3, 4)]  # more same-timestamp items than cap
    serve_feed(gh, feed, per_page=100)
    r1 = run(gh, L(per_page=100, max_issues=2), checkpoint={"since": T[0]})
    assert r1.status == "partial" and r1.next_checkpoint is not None
    assert r1.next_checkpoint["resume"] == {"after": T[1]}
    r2 = run(gh, L(per_page=100, max_issues=2), checkpoint=r1.next_checkpoint)
    assert r2.status == "failed" and r2.next_checkpoint is None and not r2.complete
    assert r2.error is not None and "cannot make progress" in r2.error
    assert "CONTEXTFORGE_GITHUB_MAX_ISSUES_PER_RUN" in r2.error


def test_exhausted_incremental_run_without_new_items_keeps_the_start_as_watermark() -> None:
    gh = FakeGitHub()
    serve_feed(gh, [], per_page=100)
    cp = {"since": T[0], "resume": {"after": T[2]}}
    r = run(gh, L(per_page=100), checkpoint=cp)
    # Everything up to the cursor was handled by earlier partial runs, so it is now the watermark.
    assert r.status == "ok" and r.complete
    assert r.next_checkpoint == {"since": T[2], "replay_from": T[0]}


def test_bootstrap_newest_window_never_infers_disappearance() -> None:
    gh = FakeGitHub()
    serve_feed(gh, [synthetic_issue(n, T[n]) for n in range(1, 8)], per_page=2)
    r = run(gh, L(per_page=2, max_pages=1))
    assert [d.source_id.split("#")[1] for d in r.drafts] == ["7", "6"]  # newest window only
    assert r.next_checkpoint is not None
    assert r.next_checkpoint["bootstrap"]["history_complete"] is False
    # The connector has no delete path at all: it only ever returns drafts to upsert.
    assert not hasattr(r, "tombstones") and not hasattr(r, "deleted")


def test_link_header_pointing_at_another_host_is_refused() -> None:
    gh = FakeGitHub()
    gh.responder = lambda req: (
        httpx.Response(
            200,
            json=gh.pages[0],
            headers={"link": '<https://evil.example/issues?page=2>; rel="next"'},
        )
        if req.url.path.endswith("/issues")
        else None
    )
    r = run(gh, token="ghp_" + "t" * 36)
    assert r.status == "failed" and "outside" in (r.error or "")
    assert all(rq.url.host == "api.github.com" for rq in gh.requests)


def test_oversized_and_invalid_responses_fail_cleanly() -> None:
    gh = FakeGitHub()
    gh.responder = lambda req: (
        httpx.Response(200, content=b"not json") if req.url.path.endswith("/issues") else None
    )
    assert run(gh).status == "failed"
    gh2 = FakeGitHub()
    gh2.responder = lambda req: (
        httpx.Response(200, json={"not": "a list"}) if req.url.path.endswith("/issues") else None
    )
    assert run(gh2).status == "failed"


def test_response_size_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    import contextforge.connectors.github_issues as mod

    monkeypatch.setattr(mod, "MAX_RESPONSE_BYTES", 100)
    r = run(FakeGitHub())
    assert r.status == "failed" and "size" in (r.error or "")


def test_unauthenticated_by_default_and_token_only_sent_when_configured() -> None:
    gh = FakeGitHub()
    run(gh)
    assert all("authorization" not in rq.headers for rq in gh.requests)
    gh2 = FakeGitHub()
    run(gh2, token="ghp_" + "z" * 36)
    assert all(rq.headers["authorization"].startswith("Bearer ") for rq in gh2.requests)


def test_token_never_reaches_logs_or_errors(caplog: pytest.LogCaptureFixture) -> None:
    token = "ghp_" + "q" * 36
    gh = FakeGitHub()
    gh.responder = lambda req: httpx.Response(500) if req.url.path.endswith("/issues") else None
    with caplog.at_level(logging.DEBUG):
        r = run(gh, L(max_retries=0), token=token)
    assert token not in (r.error or "") and token not in caplog.text


def test_rate_limit_exceptions_carry_wait() -> None:
    assert RateLimited(42).wait_s == 42
    assert isinstance(RateLimited(1), GitHubError)


def test_gzip_encoded_responses_are_decoded_exactly_once() -> None:
    """Regression: GitHub serves gzip; double-decoding crashed the first live ingest."""
    import gzip
    import json

    gh = FakeGitHub()
    base_pages = gh.pages

    def gz(req: httpx.Request) -> httpx.Response | None:
        if req.url.path == "/repos/fastapi/fastapi":
            body, extra = gh.repo, {}
        elif req.url.path.endswith("/issues"):
            body = base_pages[int(req.url.params.get("page", "1")) - 1]
            page = int(req.url.params.get("page", "1"))
            extra = (
                {"link": f'<{API}/repos/fastapi/fastapi/issues?page=2>; rel="next"'}
                if page == 1
                else {}
            )
        else:
            return None
        return httpx.Response(
            200,
            content=gzip.compress(json.dumps(body).encode()),
            headers={"content-encoding": "gzip", "content-type": "application/json", **extra},
        )

    gh.responder = gz
    r = run(gh)
    assert r.status == "ok" and len(r.drafts) == 4


def test_undecodable_body_is_a_clean_failure_not_a_crash() -> None:
    gh = FakeGitHub()
    gh.responder = lambda req: (
        httpx.Response(200, content=b"not gzip at all", headers={"content-encoding": "gzip"})
        if req.url.path.endswith("/issues")
        else None
    )
    r = run(gh)
    assert r.status == "failed" and "invalid HTTP response" in (r.error or "")


# ----------------------------------------------------------------------- Phase 3: replay overlap
def requested_since(gh: FakeGitHub) -> str:
    return gh.issue_requests()[-1].url.params["since"]


def test_an_item_skipped_by_page_shifting_during_one_run_is_recovered_by_the_next() -> None:
    """Mutable pagination: simulate item #2 slipping across a page boundary in run 1."""
    gh = FakeGitHub()
    full = [synthetic_issue(n, T[n]) for n in (1, 2, 3, 4)]
    feed = [i for i in full if i["number"] != 2]  # what run 1 happened to see
    serve_feed(gh, feed, per_page=100)
    r1 = run(gh, L(per_page=100), checkpoint={"since": T[0]})
    assert sorted(d.source_id.split("#")[1] for d in r1.drafts) == ["1", "3", "4"]
    assert r1.next_checkpoint == {
        "since": T[4],
        "replay_from": T[0],
    }  # #2 is older than the watermark
    feed[:] = full  # the listing is stable again
    r2 = run(gh, L(per_page=100), checkpoint=r1.next_checkpoint)
    assert requested_since(gh).startswith(T[0][:10]) and "2" in {
        d.source_id.split("#")[1] for d in r2.drafts
    }
    assert r2.next_checkpoint == {"since": T[4], "replay_from": T[4]}  # window moved forward


def test_replay_cursor_is_validated_and_never_ahead_of_the_watermark() -> None:
    gh = FakeGitHub()
    serve_feed(gh, [], per_page=100)
    for bad in ("garbage", T[3]):  # unparseable, or newer than `since`
        r = run(gh, L(per_page=100), checkpoint={"since": T[1], "replay_from": bad})
        assert r.status == "failed" and "replay cursor" in (r.error or "")


def test_replay_never_deletes_or_tombstones_anything() -> None:
    gh = FakeGitHub()
    serve_feed(gh, [synthetic_issue(1, T[1])], per_page=100)
    r = run(gh, L(per_page=100), checkpoint={"since": T[0], "replay_from": T[0]})
    assert not hasattr(r, "tombstones") and [d.source_id for d in r.drafts] == [
        "github_issue:fastapi/fastapi#1"
    ]  # a listing never implies deletion: absent issues are simply not mentioned


def test_malformed_items_are_skipped_not_fatal_and_counted() -> None:
    gh = FakeGitHub()
    good = synthetic_issue(1, T[1])
    bad = {"number": "not-a-number", "title": 7, "updated_at": "nope", "html_url": "http://x"}
    serve_feed(gh, [good, bad], per_page=100)
    r = run(gh, L(per_page=100), checkpoint={"since": T[0]})
    assert [d.source_id.split("#")[1] for d in r.drafts] == ["1"]
    assert r.stats.malformed_skipped >= 1 and r.status == "ok"
