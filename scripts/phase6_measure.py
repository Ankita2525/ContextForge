#!/usr/bin/env python3
"""Phase 6 measured-performance driver for the PUBLIC-profile verified HTTP API.

Starts the API for ONE experiment topology (single node or 3-node cluster), checks the physical
profile, measures cold behaviour, warms up, runs closed-loop concurrency levels per request kind
with repeats, evaluates the SLO TARGETS (declared below, before any trial; never tuned afterwards),
and writes a small content-free JSON artifact. It never touches the development stack: it refuses
any env file that is not an experiment public-profile file and any dev port.

  uv run python scripts/phase6_measure.py --label single --env ops/profiles/phase6/public.single.env
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from contextforge.config import Settings
from contextforge.loadtest import (
    KINDS,
    SloTarget,
    Workload,
    check_target,
    evaluate_slo,
    parse_request_log,
    run_level,
    summarize,
)

ROOT = Path(__file__).resolve().parent.parent

# SLO TARGETS, fixed before the first trial. They are modest local targets for this machine and
# workload (a loopback API, one uvicorn process, 12 CPUs shared with the load generator); they are
# not guarantees and are not adjusted after observing results.
SLOS = [
    SloTarget("c=1 bm25 p95", "bm25", 1, "p95_ms", 150),
    SloTarget("c=1 vector p95", "vector", 1, "p95_ms", 250),
    SloTarget("c=1 hybrid p95", "hybrid", 1, "p95_ms", 300),
    SloTarget("c=1 context p95", "context", 1, "p95_ms", 400),
    SloTarget("c=8 hybrid p95", "hybrid", 8, "p95_ms", 1500),
    SloTarget("c=8 context p95", "context", 8, "p95_ms", 2000),
    SloTarget("c=8 hybrid no 5xx", "hybrid", 8, "five_xx", 0),
    SloTarget("c=8 hybrid success rate", "hybrid", 8, "success_rate", 1.0),
    SloTarget("c=16 hybrid p95", "hybrid", 16, "p95_ms", 3000),
    SloTarget("c=16 hybrid success rate", "hybrid", 16, "success_rate", 0.99),
    SloTarget("c=16 hybrid no 5xx", "hybrid", 16, "five_xx", 0),
    SloTarget("c=32 hybrid sheds load: no 5xx", "hybrid", 32, "five_xx", 0),
    SloTarget("c=32 hybrid no timeouts", "hybrid", 32, "timeouts", 0),
]


def sh(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False).stdout.strip()  # noqa: S603
    except Exception:
        return ""


def environment(settings: Settings) -> dict[str, object]:
    docker = {}
    for name in ("cfx-os-single", "cfx-os1", "cfx-os2", "cfx-os3", "cfx-pg"):
        mem = sh(["docker", "inspect", "-f", "{{.HostConfig.Memory}}", name])
        if mem:
            docker[name] = {"mem_limit_bytes": int(mem)}
    return {
        "hardware": {
            "cpu": sh(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor(),
            "cpus": os.cpu_count(),
            "memory_bytes": int(sh(["sysctl", "-n", "hw.memsize"]) or 0),
            "docker_vm": sh(["docker", "info", "--format", "cpus={{.NCPU}} mem={{.MemTotal}}"]),
            "platform": platform.platform(),
            "python": sys.version.split()[0],
        },
        "containers": docker,
        "api": {
            "process": "one uvicorn worker (contextforge serve)",
            "max_concurrent_searches": settings.max_concurrent_searches,
            "candidate_depth": settings.candidate_depth,
            "verify_timeout_ms": settings.verify_timeout_ms,
            "search_timeout_ms": settings.search_timeout_ms,
            "opensearch_urls": len(settings.all_opensearch_urls()),
            "index_shards": settings.index_shards,
            "index_replicas": settings.index_replicas,
        },
    }


def engine_facts(settings: Settings) -> dict[str, object]:
    base = settings.all_opensearch_urls()[0]
    h = httpx.get(f"{base}/_cluster/health", timeout=10).json()
    nodes = httpx.get(f"{base}/_cat/nodes?format=json&h=name,node.role,heap.max", timeout=10).json()
    shards = httpx.get(f"{base}/_cat/shards/{settings.opensearch_alias}*?format=json&h=index,shard,prirep,state,node", timeout=10).json()
    ih = httpx.get(f"{base}/_cluster/health/{settings.opensearch_alias}", timeout=10).json()
    idx = httpx.get(f"{base}/{settings.opensearch_alias}/_settings", timeout=10).json()
    s = next(iter(idx.values()))["settings"]["index"]
    cnt = httpx.get(f"{base}/{settings.opensearch_alias}/_count", timeout=10).json()["count"]
    return {
        "cluster": {k: h[k] for k in ("cluster_name", "status", "number_of_nodes", "number_of_data_nodes", "active_primary_shards", "active_shards", "unassigned_shards")},
        "index_health": {k: ih[k] for k in ("status", "number_of_nodes", "active_primary_shards", "active_shards", "unassigned_shards")},
        "nodes": nodes,
        "shard_copies": [{k: x[k] for k in ("shard", "prirep", "state", "node")} for x in shards],
        "index_settings": {k: s.get(k) for k in ("number_of_shards", "number_of_replicas", "refresh_interval")},
        "documents": cnt,
        "opensearch_version": httpx.get(f"{base}/", timeout=10).json()["version"]["number"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--env", required=True)
    ap.add_argument("--levels", default="1,4,8,16,32")
    ap.add_argument("--kinds", default=",".join(KINDS))
    ap.add_argument("--duration", type=float, default=15.0)
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--warmup", type=int, default=60)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    env_file = (ROOT / a.env).resolve()
    if not (env_file.parent == ROOT / "ops/profiles/phase6" and env_file.name.startswith("public.")):
        print("refused: --env must be an experiment public-profile file under ops/profiles/phase6/")
        return 2
    os.environ["CONTEXTFORGE_ENV_FILE"] = str(env_file)
    settings = Settings(_env_file=str(env_file))
    assert settings.profile == "public"
    port = settings.api_port
    base = check_target(f"http://127.0.0.1:{port}")  # refuses dev ports
    out = a.out or ROOT / f"ops/measurements/phase6/load-{a.label}.json"
    log_path = ROOT / f"data/local/phase6/api-{a.label}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    queries = tuple(
        json.loads(ln)["text"] for ln in (ROOT / "eval/queries.jsonl").read_text().splitlines() if ln.strip()
    )
    wl = Workload(queries)
    # Fresh API process => the first requests are genuinely cold (embedding model not yet loaded).
    with log_path.open("w") as logf:
        proc = subprocess.Popen(  # noqa: S603
            [str(ROOT / ".venv/bin/contextforge"), "serve"], cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT, env={**os.environ},
        )
        try:
            for _ in range(120):
                try:
                    # liveness only: /readyz loads the embedding model, which would hide cold start
                    if httpx.get(f"{base}/healthz", timeout=3).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.5)
            facts = engine_facts(settings)
            result: dict[str, object] = {
                "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "label": a.label,
                "workload": {"queries": len(queries), "query_set_sha256": wl.fingerprint(), "seed": wl.seed,
                             "kinds": a.kinds, "context": {"max_items": wl.context_items, "token_budget": wl.context_budget}},  # fmt: skip
                "method": {"loop": "closed-loop workers, one HTTP/1.1 connection each", "duration_s": a.duration,
                           "repeats": a.repeats, "levels": a.levels, "warmup_requests": a.warmup,
                           "client": "python httpx threads on the same machine as the API (shares CPU)"},  # fmt: skip
                "engine": facts,
                **environment(settings),
            }
            # ---- cold probe: first requests of each kind right after process start
            cold = {}
            for k in ("bm25", "vector", "hybrid", "context"):
                first = run_level(base, k, 1, 0.01, wl).samples[0]
                nxt = [run_level(base, k, 1, 0.01, wl, repeat=i + 1).samples[0].latency_ms for i in range(3)]
                cold[k] = {"first_ms": round(first.latency_ms, 1), "status": first.status, "next_three_ms": [round(x, 1) for x in nxt]}
            result["cold_start"] = cold
            result["readyz_status"] = httpx.get(f"{base}/readyz", timeout=30).status_code
            # ---- warm-up (not measured)
            run_level(base, "hybrid", 4, 8.0, wl, repeat=99)
            # ---- measured levels
            levels = [int(x) for x in a.levels.split(",")]
            results: dict[str, dict[str, object]] = {}
            for k in a.kinds.split(","):
                for c_ in levels:
                    reps = []
                    pooled = []
                    for r in range(1 if c_ == 32 else a.repeats):
                        lv = run_level(base, k, c_, a.duration, wl, repeat=r)
                        reps.append(summarize(lv.samples, wall_s=lv.wall_s, concurrency=c_, inflight_mean=lv.inflight_mean))
                        pooled += lv.samples
                    wall = sum(x["wall_s"] for x in reps)  # type: ignore[misc]
                    inflight = sum(x["achieved_concurrency_mean"] * x["wall_s"] for x in reps) / wall  # type: ignore[operator]
                    results[f"{k}@{c_}"] = {"repeats": reps, "pooled": summarize(pooled, wall_s=wall, concurrency=c_, inflight_mean=inflight)}
                    p = results[f"{k}@{c_}"]["pooled"]
                    print(f"{k:8s} c={c_:<2d} ok={p['successes']:>5} fail={p['failures']:>4} p50={p['client_latency_success'].get('p50_ms')} p95={p['client_latency_success'].get('p95_ms')}", file=sys.stderr)  # type: ignore[index]
            result["levels"] = results
            result["slo"] = [
                {**evaluate_slo(t, results[f"{t.kind}@{t.concurrency}"]["pooled"]), "name": t.name}  # type: ignore[arg-type]
                for t in SLOS if f"{t.kind}@{t.concurrency}" in results
            ]
        finally:
            proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
    result["server_side_request_log"] = parse_request_log(log_path.read_text().splitlines())
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"wrote {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
