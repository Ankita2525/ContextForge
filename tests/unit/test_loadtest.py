"""The load harness: quantiles, accounting, determinism, safety guards and content-freedom."""

from __future__ import annotations

import json
import threading

import httpx
import pytest

from contextforge.loadtest import (
    Sample,
    SloTarget,
    UnsafeTarget,
    Workload,
    check_target,
    evaluate_slo,
    latency_stats,
    make_request,
    parse_request_log,
    quantile,
    run_level,
    summarize,
)

QUERIES = ("alpha secret-query-one", "beta secret-query-two", "gamma secret-query-three")


# ---------------------------------------------------------------- quantiles
def test_quantile_matches_known_values_and_interpolates() -> None:
    xs = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert quantile(xs, 0) == 1.0 and quantile(xs, 100) == 5.0 and quantile(xs, 50) == 3.0
    assert quantile(xs, 25) == 2.0 and quantile(xs, 90) == pytest.approx(4.6)
    assert quantile([7.0], 99) == 7.0
    ys = list(range(1, 101))
    assert quantile([float(y) for y in ys], 95) == pytest.approx(95.05)
    with pytest.raises(ValueError):
        quantile([], 50)
    with pytest.raises(ValueError):
        quantile(xs, 101)


def test_p99_is_qualified_on_small_samples_only() -> None:
    assert "p99_note" in latency_stats([float(i) for i in range(99)])
    assert "p99_note" not in latency_stats([float(i) for i in range(100)])
    assert latency_stats([]) == {"n": 0}


# ---------------------------------------------------------------- accounting
def S(
    status: int | None, ms: float, server: float | None = None, error: str | None = None
) -> Sample:
    return Sample("hybrid", status, ms, server, error)


def test_every_issued_request_is_accounted_and_failures_never_enter_success_percentiles() -> None:
    samples = [
        S(200, 10, 8),
        S(200, 20, 15),
        S(200, 30, 25),
        S(429, 1),
        S(503, 2000),
        S(None, 30000, None, "timeout"),
        S(None, 5, None, "transport"),
    ]
    out = summarize(samples, wall_s=10.0, concurrency=4, inflight_mean=3.2)
    assert out["offered_requests"] == out["completed_requests"] == 7
    assert out["successes"] == 3 and out["failures"] == 4
    assert out["status_breakdown"] == {"200": 3, "429": 1, "503": 1, "timeout": 1, "transport": 1}
    assert out["throughput_rps"] == 0.7 and out["goodput_rps"] == 0.3
    assert out["success_rate"] == pytest.approx(3 / 7, abs=1e-4)
    assert out["client_latency_success"]["max_ms"] == 30  # the 30 s timeout is NOT in here
    assert out["client_latency_success"]["n"] == 3
    assert out["server_took_success"]["p50_ms"] == 15
    assert (
        out["client_latency_failed"]["n"] == 4 and out["client_latency_failed"]["max_ms"] == 30000
    )
    assert out["requested_concurrency"] == 4 and out["achieved_concurrency_mean"] == 3.2


def test_summary_is_content_free() -> None:
    wl = Workload(QUERIES)
    out = json.dumps(summarize([S(200, 10, 8)], wall_s=1, concurrency=1, inflight_mean=1))
    for q in QUERIES:
        assert q not in out
    assert len(wl.fingerprint()) == 64 and all(q not in wl.fingerprint() for q in QUERIES)


# ---------------------------------------------------------------- workload
def test_workload_is_deterministic_per_kind_and_repeat_but_differs_across_them() -> None:
    wl = Workload(QUERIES)
    assert wl.sequence("hybrid", 50) == Workload(QUERIES).sequence("hybrid", 50)
    assert wl.sequence("hybrid", 50) != wl.sequence("bm25", 50)
    assert wl.sequence("hybrid", 50) != wl.sequence("hybrid", 50, offset=1)
    assert Workload(QUERIES, seed=1).sequence("hybrid", 50) != wl.sequence("hybrid", 50)
    assert Workload(QUERIES).fingerprint() != Workload(QUERIES[:2]).fingerprint()


def test_request_shapes_mirror_the_documented_api() -> None:
    wl = Workload(QUERIES)
    m, url, body = make_request("http://127.0.0.1:8100", "hybrid", "a b&c", wl)
    assert m == "GET" and body is None and url.startswith("http://127.0.0.1:8100/v1/public/search?")
    assert ("mode=hybrid" in url and "limit=10" in url and "a+b%26c" in url) or "a%20b%26c" in url
    m, url, body = make_request("http://127.0.0.1:8100", "context", "q", wl)
    assert (m, url) == ("POST", "http://127.0.0.1:8100/v1/public/context")
    assert body == {"query": "q", "mode": "hybrid", "max_items": 5, "token_budget": 2000}
    with pytest.raises(ValueError):
        make_request("http://x", "bogus", "q", wl)


# ---------------------------------------------------------------- safety guards
@pytest.mark.parametrize(
    "url",
    [
        "http://example.com:8100",
        "http://10.0.0.5:8100",
        "ftp://127.0.0.1:8100",
        "http://127.0.0.1",
        "nonsense",
    ],
)
def test_targets_must_be_explicit_loopback_http(url: str) -> None:
    with pytest.raises(UnsafeTarget):
        check_target(url)


@pytest.mark.parametrize("port", [8000, 3000, 9200, 15432])
def test_the_development_ports_are_refused_unless_acknowledged(port: int) -> None:
    with pytest.raises(UnsafeTarget):
        check_target(f"http://127.0.0.1:{port}")
    assert check_target(f"http://127.0.0.1:{port}", allow_dev=True).endswith(str(port))


def test_the_experiment_ports_are_accepted() -> None:
    assert check_target("http://127.0.0.1:8100") == "http://127.0.0.1:8100"
    assert check_target("http://localhost:29200") == "http://localhost:29200"


# ---------------------------------------------------------------- the runner, against a real HTTP-shaped fake
def mock_client(handler) -> httpx.Client:  # type: ignore[no-untyped-def]
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=5)


def test_closed_loop_level_accounts_every_request_and_never_exceeds_requested_concurrency() -> None:
    lock = threading.Lock()
    live = {"n": 0, "max": 0, "calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        with lock:
            live["n"] += 1
            live["max"] = max(live["max"], live["n"])
            live["calls"] += 1
            call = live["calls"]
        import time

        time.sleep(0.005)
        with lock:
            live["n"] -= 1
        if call % 7 == 0:
            return httpx.Response(429, json={"error": {"code": "too_many_requests"}})
        if call % 11 == 0:
            return httpx.Response(503, json={"error": {"code": "search_unavailable"}})
        return httpx.Response(200, json={"took_ms": 3.5})

    lv = run_level(
        "http://127.0.0.1:8100",
        "hybrid",
        4,
        0.4,
        Workload(QUERIES),
        make_client=lambda: mock_client(handler),
    )
    out = summarize(lv.samples, wall_s=lv.wall_s, concurrency=4, inflight_mean=lv.inflight_mean)
    assert out["offered_requests"] == live["calls"] > 20
    assert sum(out["status_breakdown"].values()) == out["offered_requests"]
    assert (
        set(out["status_breakdown"]) <= {"200", "429", "503"} and "429" in out["status_breakdown"]
    )
    assert live["max"] <= 4
    assert 1.0 < out["achieved_concurrency_mean"] <= 4.0
    assert out["server_took_success"]["p50_ms"] == 3.5


def test_timeouts_and_transport_errors_are_classed_not_dropped() -> None:
    n = {"i": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        n["i"] += 1
        if n["i"] % 3 == 1:
            raise httpx.ReadTimeout("slow")
        if n["i"] % 3 == 2:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"took_ms": 1})

    lv = run_level(
        "http://127.0.0.1:8100",
        "bm25",
        1,
        0.2,
        Workload(QUERIES),
        make_client=lambda: mock_client(handler),
    )
    out = summarize(lv.samples, wall_s=lv.wall_s, concurrency=1, inflight_mean=lv.inflight_mean)
    assert (
        out["status_breakdown"].get("timeout", 0) >= 1
        and out["status_breakdown"].get("transport", 0) >= 1
    )
    assert out["successes"] + out["failures"] == out["offered_requests"] == n["i"]


def test_every_worker_issues_at_least_one_request_even_for_a_tiny_duration() -> None:
    lv = run_level(
        "http://127.0.0.1:8100",
        "hybrid",
        3,
        0.001,
        Workload(QUERIES),
        make_client=lambda: mock_client(lambda r: httpx.Response(200, json={})),
    )
    assert len(lv.samples) >= 3
    with pytest.raises(ValueError):
        run_level("http://127.0.0.1:8100", "hybrid", 0, 1, Workload(QUERIES))


# ---------------------------------------------------------------- SLO evaluation and the request log
def test_slo_evaluation_uses_success_latencies_and_reports_pass_or_fail() -> None:
    ok = summarize([S(200, 100), S(200, 200), S(429, 1)], wall_s=1, concurrency=8, inflight_mean=2)
    assert evaluate_slo(SloTarget("p95", "hybrid", 8, "p95_ms", 500), ok)["pass"] is True
    assert evaluate_slo(SloTarget("p95", "hybrid", 8, "p95_ms", 150), ok)["pass"] is False
    assert evaluate_slo(SloTarget("sr", "hybrid", 8, "success_rate", 0.99), ok)["pass"] is False
    assert evaluate_slo(SloTarget("5xx", "hybrid", 8, "five_xx", 0), ok)["pass"] is True
    bad = summarize(
        [S(200, 1), S(503, 1), S(None, 1, None, "timeout")],
        wall_s=1,
        concurrency=1,
        inflight_mean=1,
    )
    assert evaluate_slo(SloTarget("5xx", "hybrid", 1, "five_xx", 0), bad)["observed"] == 1
    assert evaluate_slo(SloTarget("to", "hybrid", 1, "timeouts", 0), bad)["observed"] == 1
    with pytest.raises(ValueError):
        evaluate_slo(SloTarget("x", "hybrid", 1, "nonsense", 0), bad)


def test_request_log_summary_keeps_only_route_status_and_duration() -> None:
    lines = [
        json.dumps(
            {
                "event": "request",
                "method": "GET",
                "route": "/v1/public/search",
                "status": 200,
                "duration_ms": 12.0,
                "request_id": "r1",
            }
        ),
        json.dumps(
            {
                "event": "request",
                "method": "GET",
                "route": "/v1/public/search",
                "status": 200,
                "duration_ms": 20.0,
            }
        ),
        json.dumps({"event": "search", "query_length": 9, "hits": 3}),
        "not json",
        "",
        json.dumps(
            {
                "event": "request",
                "method": "GET",
                "route": "/v1/public/search",
                "status": 429,
                "duration_ms": 1.0,
                "note": "secret-query-one",
            }
        ),
    ]
    out = parse_request_log(lines)
    assert set(out) == {"GET /v1/public/search 200", "GET /v1/public/search 429"}
    assert out["GET /v1/public/search 200"]["n"] == 2
    assert "secret-query-one" not in json.dumps(out) and "r1" not in json.dumps(out)
