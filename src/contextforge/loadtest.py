"""Bounded, repeatable load harness for the VERIFIED online HTTP API (Phase 6).

Design rules (each has tests):

* It drives the real API (search and Context routes over HTTP), not the engine; an optional,
  clearly labelled raw-engine arm exists only for comparison.
* Closed-loop concurrency: ``concurrency`` workers each issue the next request as soon as the
  previous one finishes, for a fixed wall-clock duration. Offered load therefore equals issued
  requests; requested vs achieved concurrency is recorded (achieved = mean in-flight, measured).
* Statistics are computed from SUCCESSFUL responses only; failures (4xx/5xx, timeouts, transport
  errors) are counted by class and their latencies are reported separately, never mixed in.
* The workload is deterministic: a seeded sample of the genuine query texts, the same sequence for
  every arm/topology; artifacts hold counts, timings and configuration only: never query text,
  response bodies, tokens or document content (a test asserts this).
* Safety: loopback targets only, and the development API/UI ports are refused unless explicitly
  acknowledged, so a load experiment cannot be pointed at the dev stack by accident.
"""

from __future__ import annotations

import hashlib
import random
import statistics
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

DEV_PORTS = frozenset({8000, 3000, 9200, 15432})  # development API, UI, engine, database
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
KINDS = ("bm25", "vector", "hybrid", "context")


class UnsafeTarget(ValueError):
    """The load target is not an acceptable experiment target (message is a short code)."""


def check_target(url: str, *, allow_dev: bool = False) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or parts.hostname not in LOOPBACK:
        raise UnsafeTarget("target must be a loopback http(s) URL")
    if parts.port is None:
        raise UnsafeTarget("target must name an explicit port")
    if parts.port in DEV_PORTS and not allow_dev:
        raise UnsafeTarget("refusing a development-stack port without explicit acknowledgement")
    return f"{parts.scheme}://{parts.hostname}:{parts.port}"


def quantile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolated quantile (q in [0, 100]) of an ascending sequence."""
    if not sorted_values:
        raise ValueError("no samples")
    if not 0 <= q <= 100:
        raise ValueError("q must be within [0, 100]")
    pos = (len(sorted_values) - 1) * q / 100
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


@dataclass(frozen=True)
class Sample:
    kind: str
    status: int | None  # HTTP status, or None for a transport-level failure
    latency_ms: float
    server_ms: float | None = None  # ``took_ms`` reported inside a successful response
    error: str | None = None  # "timeout" | "transport" | None
    started_s: float = 0.0  # seconds since the level began


def latency_stats(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0}
    s = sorted(values)
    out: dict[str, Any] = {
        "n": len(s),
        "p50_ms": round(quantile(s, 50), 2),
        "p95_ms": round(quantile(s, 95), 2),
        "p99_ms": round(quantile(s, 99), 2),
        "max_ms": round(s[-1], 2),
        "mean_ms": round(statistics.fmean(s), 2),
    }
    if len(s) < 100:  # a p99 from fewer than 100 samples is the maximum or interpolated: qualify it
        out["p99_note"] = "fewer than 100 samples: p99 is not a stable estimate"
    return out


def summarize(
    samples: Sequence[Sample], *, wall_s: float, concurrency: int, inflight_mean: float
) -> dict[str, Any]:
    """Account for EVERY issued request: successes, each error class, throughput and goodput."""
    ok = [s for s in samples if s.status is not None and 200 <= s.status < 300]
    status = Counter(
        str(s.status) if s.status is not None else (s.error or "transport") for s in samples
    )
    failed = [s for s in samples if s not in ok]
    return {
        "requested_concurrency": concurrency,
        "achieved_concurrency_mean": round(inflight_mean, 2),
        "offered_requests": len(samples),
        "completed_requests": len(samples),
        "successes": len(ok),
        "failures": len(failed),
        "status_breakdown": dict(sorted(status.items())),
        "wall_s": round(wall_s, 3),
        "throughput_rps": round(len(samples) / wall_s, 2) if wall_s > 0 else 0.0,
        "goodput_rps": round(len(ok) / wall_s, 2) if wall_s > 0 else 0.0,
        "success_rate": round(len(ok) / len(samples), 4) if samples else 0.0,
        "client_latency_success": latency_stats([s.latency_ms for s in ok]),
        "server_took_success": latency_stats([s.server_ms for s in ok if s.server_ms is not None]),
        "client_latency_failed": latency_stats([s.latency_ms for s in failed]),
    }


@dataclass(frozen=True)
class Workload:
    """A deterministic, seeded sequence of (kind, query-index) pairs over a fixed query set."""

    queries: tuple[str, ...]
    seed: int = 20261223
    context_items: int = 5
    context_budget: int = 2000

    def fingerprint(self) -> str:
        h = hashlib.sha256()
        for q in self.queries:
            h.update(q.encode())
            h.update(b"\0")
        return h.hexdigest()

    def sequence(self, kind: str, n: int, offset: int = 0) -> list[int]:
        rng = random.Random(f"{self.seed}:{kind}:{offset}")  # noqa: S311 - seeded workload, not security
        return [rng.randrange(len(self.queries)) for _ in range(n)]


@dataclass
class Level:
    kind: str
    concurrency: int
    duration_s: float
    samples: list[Sample] = field(default_factory=list)
    wall_s: float = 0.0
    inflight_mean: float = 0.0


def make_request(
    base: str, kind: str, q: str, w: Workload
) -> tuple[str, str, dict[str, Any] | None]:
    """(method, url-with-query, json-body) for one workload item. Mirrors the documented API."""
    if kind == "context":
        body = {
            "query": q,
            "mode": "hybrid",
            "max_items": w.context_items,
            "token_budget": w.context_budget,
        }
        return "POST", f"{base}/v1/public/context", body
    if kind not in {"bm25", "vector", "hybrid"}:
        raise ValueError(f"unknown kind {kind!r}")
    return (
        "GET",
        f"{base}/v1/public/search?{httpx.QueryParams({'q': q, 'mode': kind, 'limit': 10})}",
        None,
    )


def one_request(
    client: httpx.Client, base: str, kind: str, q: str, w: Workload, t0: float
) -> Sample:
    method, url, body = make_request(base, kind, q, w)
    started = time.perf_counter()
    try:
        r = client.request(method, url, json=body) if body is not None else client.get(url)
        ms = (time.perf_counter() - started) * 1000
        server_ms: float | None = None
        if r.status_code == 200:
            try:
                v = r.json().get("took_ms")
                server_ms = float(v) if isinstance(v, int | float) else None
            except ValueError:
                server_ms = None
        return Sample(kind, r.status_code, ms, server_ms, None, started - t0)
    except httpx.TimeoutException:
        return Sample(
            kind, None, (time.perf_counter() - started) * 1000, None, "timeout", started - t0
        )
    except httpx.HTTPError:
        return Sample(
            kind, None, (time.perf_counter() - started) * 1000, None, "transport", started - t0
        )


def run_level(
    base: str,
    kind: str,
    concurrency: int,
    duration_s: float,
    workload: Workload,
    *,
    repeat: int = 0,
    timeout_s: float = 30.0,
    clock: Callable[[], float] = time.perf_counter,
    make_client: Callable[[], httpx.Client] | None = None,
) -> Level:
    """Closed-loop level: ``concurrency`` workers issue requests back to back until the deadline
    (each issues at least one, so a very short probe still measures one request)."""
    if concurrency < 1 or duration_s <= 0:
        raise ValueError("concurrency >= 1 and duration > 0 required")
    level = Level(kind, concurrency, duration_s)
    seq = workload.sequence(kind, 100_000, offset=repeat)
    counter = {"i": 0}
    inflight = {"n": 0, "area": 0.0, "last": 0.0}
    lock = threading.Lock()
    t0 = clock()
    deadline = t0 + duration_s

    def touch(delta: int) -> None:  # time-weighted mean in-flight count
        now = clock()
        inflight["area"] += inflight["n"] * (now - inflight["last"])
        inflight["last"] = now
        inflight["n"] += delta

    inflight["last"] = t0

    def worker() -> None:
        client = (make_client or (lambda: httpx.Client(timeout=timeout_s)))()
        try:
            issued = 0
            while issued == 0 or clock() < deadline:  # every worker issues at least one request
                issued += 1
                with lock:
                    idx = seq[counter["i"] % len(seq)]
                    counter["i"] += 1
                    touch(+1)
                s = one_request(client, base, kind, workload.queries[idx], workload, t0)
                with lock:
                    touch(-1)
                    level.samples.append(s)
        finally:
            client.close()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(concurrency)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(duration_s + timeout_s + 10)
    level.wall_s = clock() - t0
    with lock:
        touch(0)
        level.inflight_mean = inflight["area"] / level.wall_s if level.wall_s else 0.0
    return level


@dataclass(frozen=True)
class SloTarget:
    """A target declared BEFORE the trials. ``kind``/``concurrency`` select the level."""

    name: str
    kind: str
    concurrency: int
    metric: str  # "p95_ms" | "success_rate" | "five_xx" | "timeouts"
    limit: float


def evaluate_slo(target: SloTarget, summary: dict[str, Any]) -> dict[str, Any]:
    if target.metric == "p95_ms":
        v = summary["client_latency_success"].get("p95_ms")
        ok = v is not None and v <= target.limit
    elif target.metric == "success_rate":
        v = summary["success_rate"]
        ok = v >= target.limit
    elif target.metric == "five_xx":
        v = sum(n for k, n in summary["status_breakdown"].items() if k.startswith("5"))
        ok = v <= target.limit
    elif target.metric == "timeouts":
        v = summary["status_breakdown"].get("timeout", 0) + summary["status_breakdown"].get(
            "transport", 0
        )
        ok = v <= target.limit
    else:
        raise ValueError("unknown SLO metric")
    return {
        "target": target.name,
        "metric": target.metric,
        "limit": target.limit,
        "observed": v,
        "pass": bool(ok),
    }


def parse_request_log(lines: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Content-free server-side view from the API's own structured request log: per route
    template and status, the handler wall time. Query text is never in these records."""
    import json

    by: dict[str, list[float]] = {}
    for ln in lines:
        if not ln.startswith("{"):
            continue
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if r.get("event") != "request" or "route" not in r or "duration_ms" not in r:
            continue
        by.setdefault(f"{r.get('method')} {r['route']} {r.get('status')}", []).append(
            float(r["duration_ms"])
        )
    return {k: latency_stats(v) for k, v in sorted(by.items())}
