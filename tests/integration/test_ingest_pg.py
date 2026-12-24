"""Connector -> PostgreSQL authority, with the SYNTHETIC GitHub fake and REAL PostgreSQL."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.db.store import RecordStore
from contextforge.ingest import ingest_github_issues
from contextforge.sources import get_github_source
from tests.fakes import InMemorySearchBackend
from tests.helpers import FakeGitHub, serve_feed, synthetic_issue

SRC = get_github_source("fastapi/fastapi")
PUB = "public"


def cfg(pg_dsn: str, **kw: object) -> Settings:
    return Settings(_env_file=None, database_url=pg_dsn, **kw)  # type: ignore[arg-type,call-arg]


def test_bootstrap_ingest_persists_records_checkpoint_and_status(
    pg_dsn: str, store: RecordStore
) -> None:
    gh = FakeGitHub()
    s = ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh.transport())
    assert (s.mode, s.status, s.complete) == ("bootstrap", "ok", True)
    assert s.applied == {"inserted": 4}
    recs = store.all_for_source(PUB, SRC.source_key)
    assert sorted(r.draft.extra["number"] for r in recs) == [99, 100, 103, 105]
    assert all(r.draft.corpus_id == "public" and r.version_seq == 1 for r in recs)
    state = store.get_sync_state(PUB, SRC.source_key)
    assert state is not None and state.last_status == "ok" and state.last_success_at is not None
    assert state.checkpoint["since"] == "2026-03-05T10:00:00Z"
    assert state.last_run["fetch"]["pull_requests_skipped"] == 1


def test_rerun_is_idempotent_duplicates_not_new_versions(pg_dsn: str, store: RecordStore) -> None:
    gh = FakeGitHub()
    ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh.transport())
    # incremental run re-delivers the same feed (boundary overlap): nothing may change
    again = ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh.transport())
    assert again.mode == "incremental"
    assert set(again.applied) <= {"duplicate"} and again.applied.get("duplicate", 0) >= 1
    assert all(r.version_seq == 1 for r in store.all_for_source(PUB, SRC.source_key))


def test_source_edit_creates_a_new_version_and_old_delivery_is_stale(
    pg_dsn: str, store: RecordStore
) -> None:
    gh = FakeGitHub()
    ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh.transport())
    edited = gh.pages[1][0]
    edited["title"] = "[SYNTHETIC FIXTURE] edited title"
    edited["updated_at"] = "2026-03-06T00:00:00Z"
    s = ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh.transport())
    assert s.applied.get("updated") == 1
    rec = store.get(PUB, "github_issue:fastapi/fastapi#100")
    assert rec is not None and rec.version_seq == 2 and "edited" in rec.draft.title
    # an out-of-order, older copy of the same issue arrives later
    edited["title"] = "[SYNTHETIC FIXTURE] OLD title"
    edited["updated_at"] = "2026-03-01T07:00:00Z"
    from contextforge.connectors.github_issues import ConnectorLimits, normalize_issue

    stale = normalize_issue(edited, SRC, ConnectorLimits())
    assert store.apply(stale).outcome.value == "stale"  # type: ignore[arg-type]
    again = store.get(PUB, "github_issue:fastapi/fastapi#100")
    assert again is not None and "edited" in again.draft.title and again.version_seq == 2


def test_rate_limited_run_keeps_existing_checkpoint_and_marks_status(
    pg_dsn: str, store: RecordStore
) -> None:
    gh = FakeGitHub()
    ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh.transport())
    before = store.get_sync_state(PUB, SRC.source_key)
    assert before is not None
    gh2 = FakeGitHub()
    gh2.responder = lambda req: httpx.Response(
        403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "2000000000"}
    )
    s = ingest_github_issues(
        cfg(pg_dsn, github_max_rate_limit_wait_s=1), store, SRC, transport=gh2.transport(),
        sleep=lambda _s: None,
    )  # fmt: skip
    after = store.get_sync_state(PUB, SRC.source_key)
    assert s.status == "rate_limited" and after is not None
    assert after.last_status == "rate_limited"
    assert after.checkpoint == before.checkpoint  # unchanged: no gaps
    assert after.last_success_at == before.last_success_at  # not a successful sync
    assert store.counts()["tombstoned"] == 0  # failure never deletes


def test_failed_run_never_tombstones_existing_records(pg_dsn: str, store: RecordStore) -> None:
    gh = FakeGitHub()
    ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh.transport())
    gh2 = FakeGitHub()
    gh2.responder = lambda req: httpx.Response(404) if req.url.path.endswith("/issues") else None
    s = ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh2.transport())
    assert s.status == "failed"
    counts = store.counts()
    assert counts["total"] == 4 and counts["tombstoned"] == 0


def test_sources_endpoint_reports_real_sync_state(pg_dsn: str, store: RecordStore) -> None:
    ingest_github_issues(cfg(pg_dsn), store, SRC, transport=FakeGitHub().transport())
    app = create_app(cfg(pg_dsn), backend=InMemorySearchBackend())  # search fake is irrelevant here
    r = TestClient(app).get("/v1/public/sources")
    assert r.status_code == 200
    src = r.json()["sources"][0]
    assert src["source_key"] == "github:fastapi/fastapi" and src["repository_license_spdx"] == "MIT"
    assert src["last_status"] == "ok" and src["last_success_at"] is not None
    assert src["checkpoint_since"] == "2026-03-05T10:00:00Z"
    assert "not real time" in r.json()["note"]
    assert "license" not in src and "not the rights in an individual issue" in src["content_notice"]
    assert src["checkpoint_resume_after"] is None
    assert src["bootstrap"]["scope"] == "newest_window"


@pytest.mark.parametrize("path", ["/readyz"])
def test_readyz_reports_database_ok(pg_dsn: str, path: str) -> None:
    app = create_app(cfg(pg_dsn), backend=InMemorySearchBackend())
    r = TestClient(app).get(path)
    assert r.status_code == 200 and r.json()["checks"]["database"]["ok"] is True


def test_readyz_fails_when_database_is_down() -> None:
    bad = Settings(_env_file=None, database_url="postgresql://u:pw-not-real@127.0.0.1:1/x")  # type: ignore[arg-type,call-arg]
    r = TestClient(create_app(bad, backend=InMemorySearchBackend())).get("/readyz")
    assert r.status_code == 503 and r.json()["checks"]["database"]["ok"] is False
    assert "pw-not-real" not in r.text


# ---- checkpoint contract, persisted (review item 1) -------------------------------------------
DAY = [f"2026-02-0{d}T00:00:00Z" for d in range(1, 10)]


def feed_of(*pairs: tuple[int, int]) -> list[dict]:
    return [synthetic_issue(n, DAY[d]) for n, d in pairs]


def seed_checkpoint(store: RecordStore, checkpoint: dict) -> None:
    from contextforge.domain import SourceType

    store.save_sync_state(PUB, SRC.source_key, SourceType.GITHUB_ISSUE, status="ok",
                          checkpoint=checkpoint, run={}, error=None, success=True)  # fmt: skip


def persisted(store: RecordStore):
    state = store.get_sync_state(PUB, SRC.source_key)
    assert state is not None
    return state


def test_mid_run_5xx_persists_the_prior_checkpoint_but_keeps_fetched_records(
    pg_dsn: str, store: RecordStore
) -> None:
    prior = {"since": DAY[0]}
    seed_checkpoint(store, prior)
    gh = FakeGitHub()
    items = feed_of((1, 1), (2, 2), (3, 3), (4, 4))
    serve_feed(gh, items, per_page=2)
    serve = gh.responder
    assert serve is not None
    gh.responder = lambda req: (
        httpx.Response(500)
        if req.url.path.endswith("/issues") and req.url.params.get("page") == "2"
        else serve(req)
    )
    s = ingest_github_issues(
        cfg(pg_dsn, github_per_page=2, github_max_retries=0), store, SRC,
        transport=gh.transport(), sleep=lambda _s: None,
    )  # fmt: skip
    assert s.status == "failed" and not s.complete
    st = persisted(store)
    assert st.checkpoint == prior  # committed checkpoint untouched despite one fetched page
    assert st.last_status == "failed" and st.last_error
    assert st.last_success_at is not None  # from the seeded ok run, not advanced by this one
    # Page 1 was applied (idempotent replay is safe) ...
    assert sorted(r.draft.extra["number"] for r in store.all_for_source(PUB, SRC.source_key)) == [
        1,
        2,
    ]
    # ... and the next healthy run resumes from the committed checkpoint and converges.
    gh2 = FakeGitHub()
    serve_feed(gh2, items, per_page=2)
    s2 = ingest_github_issues(cfg(pg_dsn, github_per_page=2), store, SRC, transport=gh2.transport())
    assert s2.status == "ok" and s2.complete
    assert sorted(r.draft.extra["number"] for r in store.all_for_source(PUB, SRC.source_key)) == [
        1,
        2,
        3,
        4,
    ]
    assert persisted(store).checkpoint["since"] == DAY[4]
    assert all(r.version_seq == 1 for r in store.all_for_source(PUB, SRC.source_key))


def test_mid_run_rate_limit_persists_the_prior_checkpoint(pg_dsn: str, store: RecordStore) -> None:
    prior = {"since": DAY[0]}
    seed_checkpoint(store, prior)
    gh = FakeGitHub()
    serve_feed(gh, feed_of((1, 1), (2, 2), (3, 3)), per_page=2)
    serve = gh.responder
    assert serve is not None
    limited = httpx.Response(
        403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "2000000000"}
    )
    gh.responder = lambda req: (
        limited
        if req.url.path.endswith("/issues") and req.url.params.get("page") == "2"
        else serve(req)
    )
    s = ingest_github_issues(
        cfg(pg_dsn, github_per_page=2, github_max_rate_limit_wait_s=1), store, SRC,
        transport=gh.transport(), sleep=lambda _s: None,
    )  # fmt: skip
    assert s.status == "rate_limited" and not s.complete
    st = persisted(store)
    assert st.checkpoint == prior and st.last_status == "rate_limited"
    assert store.counts()["tombstoned"] == 0


def test_bounded_continuation_persists_watermark_and_cursor_then_completes(
    pg_dsn: str, store: RecordStore
) -> None:
    seed_checkpoint(store, {"since": DAY[0]})
    gh = FakeGitHub()
    serve_feed(gh, feed_of((1, 1), (2, 2), (3, 2), (4, 3), (5, 4)), per_page=100)
    small = cfg(pg_dsn, github_max_issues_per_run=2)
    numbers = lambda: sorted(  # noqa: E731
        r.draft.extra["number"] for r in store.all_for_source(PUB, SRC.source_key)
    )

    s1 = ingest_github_issues(small, store, SRC, transport=gh.transport())
    assert s1.status == "partial" and not s1.complete
    cp1 = persisted(store).checkpoint
    assert cp1 == {"since": DAY[0], "resume": {"after": DAY[2]}}  # watermark frozen, cursor moved
    assert persisted(store).last_status == "partial"
    assert numbers() == [1, 2]

    s2 = ingest_github_issues(small, store, SRC, transport=gh.transport())
    assert s2.status == "partial"
    assert persisted(store).checkpoint["since"] == DAY[0]
    assert 3 in numbers()  # the equal-timestamp sibling of #2 was not skipped

    seen: list[str] = []
    for _ in range(5):
        s = ingest_github_issues(small, store, SRC, transport=gh.transport())
        seen.append(s.status)
        if s.complete:
            break
    assert seen[-1] == "ok"
    assert numbers() == [1, 2, 3, 4, 5]
    final = persisted(store)
    assert (
        final.checkpoint == {"since": DAY[4], "replay_from": DAY[0]} and final.last_status == "ok"
    )
    assert all(r.version_seq == 1 for r in store.all_for_source(PUB, SRC.source_key))


def test_stalled_continuation_fails_safely_and_keeps_checkpoint(
    pg_dsn: str, store: RecordStore
) -> None:
    seed_checkpoint(store, {"since": DAY[0]})
    gh = FakeGitHub()
    serve_feed(gh, feed_of((1, 1), (2, 1), (3, 1)), per_page=100)  # 3 items share one timestamp
    small = cfg(pg_dsn, github_max_issues_per_run=2)
    assert ingest_github_issues(small, store, SRC, transport=gh.transport()).status == "partial"
    before = persisted(store).checkpoint
    s = ingest_github_issues(small, store, SRC, transport=gh.transport())
    assert s.status == "failed" and s.error and "cannot make progress" in s.error
    assert persisted(store).checkpoint == before  # no repeated advance, no corruption
    # Raising the cap resolves it without any manual state surgery.
    ok = ingest_github_issues(cfg(pg_dsn), store, SRC, transport=gh.transport())
    assert ok.status == "ok" and persisted(store).checkpoint == {
        "since": DAY[1],
        "replay_from": DAY[0],
    }


def test_failed_bootstrap_sets_no_checkpoint_and_newest_window_never_tombstones(
    pg_dsn: str, store: RecordStore
) -> None:
    gh = FakeGitHub()
    gh.responder = lambda req: httpx.Response(500) if req.url.path.endswith("/issues") else None
    s = ingest_github_issues(
        cfg(pg_dsn, github_max_retries=0), store, SRC, transport=gh.transport(),
        sleep=lambda _s: None,
    )  # fmt: skip
    assert s.status == "failed" and persisted(store).checkpoint == {}

    # An old record outside the newest window must survive a bounded bootstrap untouched.
    old = synthetic_issue(1, DAY[0])
    items = [old, *feed_of((2, 5), (3, 6), (4, 7))]
    from contextforge.connectors.github_issues import ConnectorLimits, normalize_issue

    draft = normalize_issue(old, SRC, ConnectorLimits())
    assert not isinstance(draft, str)
    store.apply(draft)
    gh2 = FakeGitHub()
    serve_feed(gh2, items, per_page=100)
    s2 = ingest_github_issues(cfg(pg_dsn, github_max_issues_per_run=2), store, SRC,
                              transport=gh2.transport())  # fmt: skip
    assert s2.mode == "bootstrap" and s2.status == "ok"
    cp = persisted(store).checkpoint
    assert (
        cp["bootstrap"]["scope"] == "newest_window" and cp["bootstrap"]["history_complete"] is False
    )
    assert cp["bootstrap"]["stopped_by"] == "capped"
    counts = store.counts()
    assert counts["tombstoned"] == 0 and counts["total"] == 3
    kept = store.get(PUB, "github_issue:fastapi/fastapi#1")
    assert kept is not None and not kept.tombstoned and kept.version_seq == 1
