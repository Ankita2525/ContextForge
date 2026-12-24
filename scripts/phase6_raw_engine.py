#!/usr/bin/env python3
"""OPTIONAL comparison arm, clearly labelled RAW ENGINE: the same seeded queries sent straight to
the OpenSearch alias as a BM25 `multi_match` (size 10) with NO authority verification, no scope
filter, no embedding and no API. It exists only to show how much of the verified API's latency is
the engine itself; it is not a product path and its numbers must not be compared as 'search speed'.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from pathlib import Path

import httpx

from contextforge.config import Settings
from contextforge.loadtest import Sample, Workload, check_target, summarize

ROOT = Path(__file__).resolve().parent.parent


def level(base: str, alias: str, wl: Workload, conc: int, dur: float) -> dict[str, object]:
    seq = wl.sequence("bm25", 100000, offset=0)
    samples: list[Sample] = []
    lock = threading.Lock()
    counter = {"i": 0}
    t0 = time.perf_counter()

    def worker() -> None:
        with httpx.Client(timeout=30) as c:
            first = True
            while first or time.perf_counter() - t0 < dur:
                first = False
                with lock:
                    q = wl.queries[seq[counter["i"] % len(seq)]]
                    counter["i"] += 1
                body = {"size": 10, "_source": False, "query": {"bool": {"must": [{"multi_match": {"query": q, "fields": ["title^2", "content"]}}], "filter": [{"term": {"corpus_id": "public"}}, {"term": {"visibility": "public"}}, {"term": {"tombstoned": False}}]}}}
                s = time.perf_counter()
                try:
                    r = c.post(f"{base}/{alias}/_search", json=body)
                    ms = (time.perf_counter() - s) * 1000
                    smp = Sample("engine_bm25", r.status_code, ms, float(r.json().get("took", 0)) if r.status_code == 200 else None, None, s - t0)
                except httpx.HTTPError:
                    smp = Sample("engine_bm25", None, (time.perf_counter() - s) * 1000, None, "transport", s - t0)
                with lock:
                    samples.append(smp)

    ts = [threading.Thread(target=worker) for _ in range(conc)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    wall = time.perf_counter() - t0
    return summarize(samples, wall_s=wall, concurrency=conc, inflight_mean=float(conc))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--duration", type=float, default=10)
    a = ap.parse_args()
    env_file = (ROOT / a.env).resolve()
    if env_file.parent != ROOT / "ops/profiles/phase6":
        print("refused: experiment env files only")
        return 2
    s = Settings(_env_file=str(env_file))
    base = check_target(s.all_opensearch_urls()[0])  # refuses the development engine port
    wl = Workload(tuple(json.loads(ln)["text"] for ln in (ROOT / "eval/queries.jsonl").read_text().splitlines() if ln.strip()))
    out = {"label": a.label, "arm": "RAW ENGINE bm25 multi_match, no verification, no API", "levels": {f"c{c}": level(base, s.opensearch_alias, wl, c, a.duration) for c in (1, 8)}}
    p = ROOT / f"ops/measurements/phase6/raw-engine-{a.label}.json"
    p.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: {"p50": v["client_latency_success"]["p50_ms"], "p95": v["client_latency_success"]["p95_ms"], "n": v["successes"]} for k, v in out["levels"].items()}))  # type: ignore[attr-defined]
    _ = os
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
