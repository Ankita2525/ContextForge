"""Measure the real API's resident memory and cold-start time (public profile, single node).

Purpose: decide, from measurement and not from a guess, whether the verified API could fit a
small free hosting instance (e.g. 512 MB). Starts ONLY the experiment PostgreSQL + single-node
OpenSearch (scripts/exp.sh) and one API process, drives genuine queries, samples the API
process's RSS (``ps``), and records the OpenSearch container's memory (``docker stats``).
Writes aggregate numbers only (no query text). macOS cannot cap a process's memory, so this is a
footprint measurement, NOT a demonstration of running inside a 512 MB limit.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
ENVF = ROOT / "ops/profiles/phase6/public.single.env"
OUT = ROOT / "ops/measurements/phase7/runtime-footprint.json"
QUERIES = [
    "background tasks",
    "CORS preflight request",
    "dependency with yield",
    "gzip middleware",
    "hybrid search normalization",
    "efficient k-NN filtering",
    "OAuth2 password flow",
    "multi_match tie_breaker",
    "upload files",
    "websocket",
    "uvicorn workers docker",
    "script score",
]


def rss_mb(pid: int) -> float:
    out = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, check=True
    )
    return round(int(out.stdout.strip()) / 1024, 1)


def tree_rss_mb(pid: int) -> float:
    kids = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()
    return round(rss_mb(pid) + sum(rss_mb(int(k)) for k in kids), 1)


def docker_mem(name: str) -> dict[str, str]:
    out = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.MemPerc}}", name],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    use, pct = out.split("|")
    return {"usage": use, "percent": pct}


def main() -> int:
    subprocess.run([str(ROOT / "scripts/exp.sh"), "up", "single"], check=True, capture_output=True)
    env = {**os.environ, "CONTEXTFORGE_ENV_FILE": str(ENVF)}
    t0 = time.monotonic()
    proc = subprocess.Popen(
        [str(ROOT / ".venv/bin/contextforge"), "serve"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:8100"
    ready_s = None
    try:
        with httpx.Client(timeout=30, trust_env=False) as c:
            while time.monotonic() - t0 < 90:
                try:
                    if c.get(f"{base}/readyz").status_code == 200:
                        ready_s = round(time.monotonic() - t0, 2)
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            if ready_s is None:
                raise SystemExit("API did not become ready")
            samples = {"after_ready_before_any_query_mb": tree_rss_mb(proc.pid)}

            def run(mode: str, n: int) -> list[float]:
                lat = []
                for i in range(n):
                    q = QUERIES[i % len(QUERIES)]
                    s = time.monotonic()
                    r = c.get(
                        f"{base}/v1/public/search", params={"q": q, "mode": mode, "limit": 10}
                    )
                    r.raise_for_status()
                    lat.append((time.monotonic() - s) * 1000)
                return lat

            first_bm25 = run("bm25", 1)[0]
            run("bm25", 60)
            samples["after_60_bm25_queries_mb"] = tree_rss_mb(proc.pid)
            first_vector = run("vector", 1)[0]  # loads the embedding model
            samples["after_first_vector_query_model_loaded_mb"] = tree_rss_mb(proc.pid)
            run("hybrid", 150)
            samples["after_150_hybrid_queries_mb"] = tree_rss_mb(proc.pid)
            run("hybrid", 150)
            samples["after_300_hybrid_queries_mb"] = tree_rss_mb(proc.pid)
            os_mem = docker_mem("cfx-os-single")
        model_dir = next((ROOT / "data/local/models").iterdir())
        onnx = sorted((model_dir / "onnx").glob("*.onnx"))
        result = {
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "machine": "Apple M3 Pro (macOS, arm64), Python 3.11, one uvicorn worker, public profile, single-node OpenSearch",
            "cold_start_to_readyz_200_s": ready_s,
            "first_request_ms": {
                "bm25": round(first_bm25, 1),
                "vector_includes_model_load": round(first_vector, 1),
            },
            "api_process_rss_mb": samples,
            "embedding_model_files_bytes": {p.name: p.stat().st_size for p in onnx}
            | {"tokenizer.json": (model_dir / "tokenizer.json").stat().st_size},
            "opensearch_container_memory_single_node": os_mem,
            "note": "RSS from `ps` of the API process tree; the container limit for OpenSearch in this experiment is 1 GiB. "
            "Not run under a 512 MB cap (macOS cannot cap a process).",
        }
        OUT.write_text(json.dumps(result, indent=1) + "\n")
        print(json.dumps(result, indent=1))
    finally:
        proc.terminate()
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
        subprocess.run([str(ROOT / "scripts/exp.sh"), "down"], capture_output=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
