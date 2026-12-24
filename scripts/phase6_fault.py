#!/usr/bin/env python3
"""Phase 6 fault-injection experiment against the REAL 3-node OpenSearch cluster (profile cfx6).

An actual `docker stop` (graceful, SIGTERM) or `docker kill` (abrupt, SIGKILL) of ONE designated experiment node while a bounded closed-loop workload runs
against the verified public API; the node is then started again. Everything is timestamped on the
client's monotonic clock, relative to the workload start (t=0):

  scenario node:  stop the node that holds the PRIMARY copy of the index (or any named node)
  scenario pg:    stop the experiment PostgreSQL (the authority) for a few seconds: expected fail-closed

Timing definitions (written into the artifact):
  first_error_s / last_error_s  first / last client-observed failed request after the stop was issued
  error_window_s                last_error - first_error (0 if no request failed)
  longest_success_gap_s         longest interval with no successful response (availability gap)
  health_not_green_s            first time cluster health != green after the stop was issued
  node_rejoin_s                 from `docker start` returning until number_of_nodes == 3
  green_after_restart_s         from `docker start` returning until health is green again
Only the container names in scripts/exp.sh's allowlist can be stopped (it refuses all others).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from contextforge.config import Settings
from contextforge.loadtest import Sample, Workload, check_target, latency_stats, one_request

ROOT = Path(__file__).resolve().parent.parent
EXP = str(ROOT / "scripts/exp.sh")
CHECK_QUERIES = 24  # fixed correctness probe set per mode (first N of the seeded sequence)


def exp(*args: str) -> None:
    subprocess.run([EXP, *args], cwd=ROOT, check=True, capture_output=True)  # noqa: S603


def first_ok(urls: list[str], path: str, timeout: float = 2.0) -> Any:
    for u in urls:
        try:
            r = httpx.get(f"{u}{path}", timeout=timeout)
            if r.status_code == 200:
                return r.json()
        except httpx.HTTPError:
            continue
    return None


class Poller(threading.Thread):
    def __init__(self, urls: list[str], alias: str, t0: float) -> None:
        super().__init__(daemon=True)
        self.urls, self.alias, self.t0 = urls, alias, t0
        self.rows: list[dict[str, Any]] = []
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            h = first_ok(self.urls, f"/_cluster/health/{self.alias}")
            sh = first_ok(self.urls, f"/_cat/shards/{self.alias}*?format=json&h=prirep,state,node")
            cm = first_ok(self.urls, "/_cat/cluster_manager?format=json&h=node")
            self.rows.append(
                {
                    "t": round(time.perf_counter() - self.t0, 2),
                    "status": h and h["status"],
                    "nodes": h and h["number_of_nodes"],
                    "active_shards": h and h["active_shards"],
                    "unassigned": h and h["unassigned_shards"],
                    "initializing": h and h["initializing_shards"],
                    "primary_node": next((s["node"] for s in (sh or []) if s["prirep"] == "p" and s["state"] == "STARTED"), None),
                    "started_copies": sum(1 for s in (sh or []) if s["state"] == "STARTED"),
                    "cluster_manager": (cm[0]["node"] if cm else None),
                }
            )
            time.sleep(0.5)


def correctness_probe(base: str, wl: Workload) -> dict[str, Any]:
    out: dict[str, Any] = {}
    with httpx.Client(timeout=30) as c:
        for mode in ("bm25", "vector", "hybrid"):
            idx = wl.sequence(mode, CHECK_QUERIES, offset=777)
            lists = []
            for i in idx:
                r = c.get(f"{base}/v1/public/search", params={"q": wl.queries[i], "mode": mode, "limit": 10})
                body = r.json() if r.status_code == 200 else {}
                lists.append([(x["source_id"], x["version_seq"]) for x in body.get("results", [])] if r.status_code == 200 else None)
            out[mode] = lists
    return out


def compare_probes(pre: dict[str, Any], post: dict[str, Any]) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for mode in pre:
        same_order = same_set = 0
        n = len(pre[mode])
        for a, b in zip(pre[mode], post[mode], strict=True):
            if a is None or b is None:
                continue
            same_order += a == b
            same_set += {x[0] for x in a} == {x[0] for x in b}
        res[mode] = {"queries": n, "identical_ordered_lists": same_order, "identical_result_sets": same_set}
    return res


def run_workload_with_fault(args: argparse.Namespace, settings: Settings, base: str, wl: Workload) -> dict[str, Any]:
    urls = settings.all_opensearch_urls()
    t0 = time.perf_counter()
    poll = Poller(urls, settings.opensearch_alias, t0)
    poll.start()
    samples: list[Sample] = []
    lock = threading.Lock()
    stop = threading.Event()
    seq = wl.sequence(args.kind, 200_000, offset=4242)
    counter = {"i": 0}

    def worker() -> None:
        with httpx.Client(timeout=args.client_timeout) as c:
            while not stop.is_set():
                with lock:
                    q = wl.queries[seq[counter["i"] % len(seq)]]
                    counter["i"] += 1
                s = one_request(c, base, args.kind, q, wl, t0)
                with lock:
                    samples.append(s)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(args.concurrency)]
    for t in threads:
        t.start()
    ev: dict[str, float] = {}
    target = args.node
    if args.scenario == "node" and not target:
        shards = first_ok(urls, f"/_cat/shards/{settings.opensearch_alias}*?format=json&h=prirep,state,node") or []
        target = next(s["node"] for s in shards if s["prirep"] == "p")
    container = target if args.scenario == "node" else "cfx-pg"
    time.sleep(args.pre_s)
    ev["stop_issued"] = time.perf_counter() - t0
    exp("node", args.mode, container)
    ev["stop_returned"] = time.perf_counter() - t0
    time.sleep(args.down_s)
    ev["start_issued"] = time.perf_counter() - t0
    exp("node", "start", container)
    ev["start_returned"] = time.perf_counter() - t0
    time.sleep(args.post_s)
    stop.set()
    for t in threads:
        t.join(args.client_timeout + 5)
    poll.stop.set()
    poll.join(5)
    wall = time.perf_counter() - t0
    return {"container": container, "events_s": {k: round(v, 2) for k, v in ev.items()}, "samples": samples, "health": poll.rows, "wall_s": wall}


def analyse(run: dict[str, Any], scenario: str) -> dict[str, Any]:
    ev, samples, health = run["events_s"], run["samples"], run["health"]
    ok = [s for s in samples if s.status == 200]
    bad = [s for s in samples if s.status != 200]
    stop_t, start_t = ev["stop_issued"], ev["start_returned"]
    errs_after = sorted((s for s in bad if s.started_s >= stop_t - 0.01), key=lambda s: s.started_s)
    from collections import Counter

    classes = Counter(str(s.status) if s.status is not None else (s.error or "transport") for s in bad)
    oks = sorted(s.started_s + s.latency_ms / 1000 for s in ok)
    gaps = [b - a for a, b in zip(oks, oks[1:], strict=False)]
    d: dict[str, Any] = {
        "requests": len(samples),
        "successes": len(ok),
        "failures": len(bad),
        "failure_classes": dict(sorted(classes.items())),
        "first_error_s": round(errs_after[0].started_s, 2) if errs_after else None,
        "last_error_s": round(errs_after[-1].started_s, 2) if errs_after else None,
        "error_window_s": round(errs_after[-1].started_s - errs_after[0].started_s, 2) if errs_after else 0.0,
        "longest_success_gap_s": round(max(gaps), 2) if gaps else None,
        "latency_success_ms_by_phase": {
            "before_stop": latency_stats([s.latency_ms for s in ok if s.started_s < stop_t]),
            "during_outage": latency_stats([s.latency_ms for s in ok if stop_t <= s.started_s < ev["start_issued"]]),
            "after_restart": latency_stats([s.latency_ms for s in ok if s.started_s >= ev["start_returned"]]),
        },
        "failed_latency_ms": latency_stats([s.latency_ms for s in bad]),
    }
    # reported separately: requests that FAILED while the stop was in progress vs afterwards
    d["failures_before_stop"] = sum(1 for s in bad if s.started_s < stop_t - 0.01)
    if scenario == "node":
        nn = [h for h in health if h["status"] is not None]
        nog = next((h["t"] for h in nn if h["t"] >= stop_t and h["status"] != "green"), None)
        d["health_not_green_s"] = None if nog is None else round(nog - stop_t, 2)
        yel = [h for h in nn if h["t"] >= stop_t and h["nodes"] is not None]
        d["min_nodes_observed"] = min((h["nodes"] for h in yel), default=None)
        d["max_unassigned_observed"] = max((h["unassigned"] for h in yel), default=None)
        rj = next((h["t"] for h in nn if h["t"] >= start_t and h["nodes"] == 3), None)
        d["node_rejoin_s"] = None if rj is None else round(rj - start_t, 2)
        gr = next((h["t"] for h in nn if h["t"] >= start_t and h["status"] == "green"), None)
        d["green_after_restart_s"] = None if gr is None else round(gr - start_t, 2)
        pn = [h["primary_node"] for h in nn if h["primary_node"]]
        d["primary_node_before"] = pn[0] if pn else None
        d["primary_node_after_stop"] = next((h["primary_node"] for h in nn if h["t"] >= stop_t + 5 and h["primary_node"]), None)
        d["cluster_manager_changes"] = sorted({h["cluster_manager"] for h in nn if h["cluster_manager"]})
        d["no_response_from_cluster_rows"] = sum(1 for h in health if h["status"] is None)
    else:
        rec = next((s for s in sorted(ok, key=lambda s: s.started_s) if s.started_s >= start_t), None)
        d["first_success_after_restart_s"] = None if rec is None else round(rec.started_s - start_t, 2)
    # compress the health timeline to transitions
    comp, prev = [], None
    for h in health:
        key = (h["status"], h["nodes"], h["active_shards"], h["unassigned"], h["primary_node"], h["cluster_manager"])
        if key != prev:
            comp.append(h)
            prev = key
    d["health_transitions"] = comp
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", choices=("node", "pg"), required=True)
    ap.add_argument("--env", default="ops/profiles/phase6/public.cluster.env")
    ap.add_argument("--kind", default="hybrid")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--pre-s", type=float, default=25)
    ap.add_argument("--down-s", type=float, default=40)
    ap.add_argument("--post-s", type=float, default=45)
    ap.add_argument("--client-timeout", type=float, default=20)
    ap.add_argument("--mode", choices=("stop", "kill"), default="stop", help="stop = graceful SIGTERM (docker stop); kill = abrupt SIGKILL")
    ap.add_argument("--node", help="container to stop (default: the node holding the primary)")
    ap.add_argument("--label", required=True)
    a = ap.parse_args()
    env_file = (ROOT / a.env).resolve()
    if env_file.parent != ROOT / "ops/profiles/phase6" or not env_file.name.startswith("public."):
        print("refused: --env must be an experiment public-profile file")
        return 2
    os.environ["CONTEXTFORGE_ENV_FILE"] = str(env_file)
    settings = Settings(_env_file=str(env_file))
    assert settings.profile == "public"
    base = check_target(f"http://127.0.0.1:{settings.api_port}")
    queries = tuple(json.loads(ln)["text"] for ln in (ROOT / "eval/queries.jsonl").read_text().splitlines() if ln.strip())
    wl = Workload(queries)
    log = ROOT / f"data/local/phase6/api-fault-{a.label}.log"
    with log.open("w") as logf:
        proc = subprocess.Popen([str(ROOT / ".venv/bin/contextforge"), "serve"], cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT, env={**os.environ})  # noqa: S603
        try:
            for _ in range(120):
                try:
                    if httpx.get(f"{base}/healthz", timeout=3).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.5)
            assert httpx.get(f"{base}/readyz", timeout=60).status_code == 200
            urls = settings.all_opensearch_urls()
            pre_topology = {
                "health": first_ok(urls, f"/_cluster/health/{settings.opensearch_alias}"),
                "nodes": first_ok(urls, "/_cat/nodes?format=json&h=name,node.role,master"),
                "shards": first_ok(urls, f"/_cat/shards/{settings.opensearch_alias}*?format=json&h=prirep,state,node"),
            }
            for _ in range(80):  # warm-up
                one_request(httpx.Client(timeout=30), base, "hybrid", wl.queries[0], wl, time.perf_counter())
            pre = correctness_probe(base, wl)
            run = run_workload_with_fault(a, settings, base, wl)
            # wait for the intended health before the post-condition checks
            t_wait = time.perf_counter()
            while time.perf_counter() - t_wait < 180:
                h = first_ok(urls, f"/_cluster/health/{settings.opensearch_alias}")
                if h and h["status"] == "green" and h["number_of_nodes"] == 3:
                    break
                time.sleep(1)
            post = correctness_probe(base, wl)
            post_topology = {
                "health": first_ok(urls, f"/_cluster/health/{settings.opensearch_alias}"),
                "shards": first_ok(urls, f"/_cat/shards/{settings.opensearch_alias}*?format=json&h=prirep,state,node"),
            }
        finally:
            proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
    result = {
        "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "scenario": a.scenario,
        "label": a.label,
        "stopped_container": run["container"],
        "interruption": "docker stop (SIGTERM, graceful)" if a.mode == "stop" else "docker kill (SIGKILL, abrupt)",
        "workload": {"kind": a.kind, "concurrency": a.concurrency, "client_timeout_s": a.client_timeout, "pre_s": a.pre_s, "down_s": a.down_s, "post_s": a.post_s, "query_set_sha256": wl.fingerprint()},
        "pre_topology": pre_topology,
        "events_s": run["events_s"],
        "analysis": analyse(run, a.scenario),
        "post_topology": post_topology,
        "correctness_pre_vs_post": compare_probes(pre, post),
        "definitions": __doc__,
        "api_request_log": __import__("contextforge.loadtest", fromlist=["x"]).parse_request_log(log.read_text().splitlines()),
    }
    out = ROOT / f"ops/measurements/phase6/fault-{a.label}.json"
    out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"wrote {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
