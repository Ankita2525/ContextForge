#!/usr/bin/env python3
"""Controlled measurement of ingest-to-searchable lag, backlog convergence and crash recovery.

SCOPE AND SAFETY
* Runs ONLY against the dedicated ``*_test`` PostgreSQL database (its public schema is wiped, like
  the integration suite) and a disposable ``cf-test-*`` OpenSearch alias that is deleted at the
  end. It never touches the development corpus, the issues, or the pinned documentation.
* All documents are SYNTHETIC (labelled). Embeddings use the REAL pinned model; nothing is faked.
* The artifact written to ``ops/measurements/`` contains only timings, counts, configuration and
  hardware: no document text, no IDs, no secrets.

WHAT IS MEASURED (and what is not)
* ``commit_to_lexical_s`` / ``commit_to_vector_s``: from the moment the change is committed to the
  authority (outbox event inserted in the same transaction) until a BM25 / k-NN query returns it.
  This INCLUDES worker polling, local embedding, the index write and OpenSearch's 1 s refresh.
* ``enqueue_to_ack_s``: outbox ``completed_at - created_at`` (database clock), i.e. until the
  index write was acknowledged. Search visibility lags that by up to the refresh interval.
* It does NOT measure source-update lag (how long after an upstream change a scheduled sync notices
  it): that is bounded by the sync schedule, which this project runs manually or on a timer.
"""

from __future__ import annotations

import json
import os
import platform
import statistics
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from opensearchpy import OpenSearch

from contextforge.config import Settings
from contextforge.db.migrate import migrate_up
from contextforge.db.store import RecordStore, connect
from contextforge.domain import RecordDraft, SourceType
from contextforge.outbox import Outbox, OutboxConfig
from contextforge.retrieval.embeddings import OnnxEmbedder
from contextforge.retrieval.runtime import MODEL_SPEC, embedder_provider
from contextforge.search.backend import PublicSearchQuery, PublicVectorQuery
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.worker import IndexingWorker, SimulatedCrash, WorkerConfig

T0 = datetime(2026, 1, 1, tzinfo=UTC)
WORDS = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike".split()


def draft(n: int, version: int, token: str) -> RecordDraft:
    body = " ".join(WORDS[(n + i) % len(WORDS)] for i in range(60)) + f" {token}"
    return RecordDraft(
        source_id=f"doc_section:synthetic/freshness:docs/p{n}.md#a",
        source_key="gitdocs:synthetic/freshness",
        source_type=SourceType.DOC_SECTION,
        source_url="https://github.com/synthetic/freshness/blob/" + "a" * 40 + f"/docs/p{n}.md",
        title=f"[SYNTHETIC FIXTURE] freshness page {n}",
        content=body,
        source_updated_at=T0 + timedelta(minutes=version),
        source_version=f"v{version}",
        repository_license_spdx="MIT",
        repository_license_url="https://example.invalid/LICENSE",
        attribution="[SYNTHETIC FIXTURE]",
        extra={"repo": "synthetic/freshness", "parent_id": f"doc:synthetic/freshness:docs/p{n}.md"},
    )


def pct(xs: list[float], q: float) -> float:
    s = sorted(xs)
    pos = (len(s) - 1) * q / 100
    lo, hi = int(pos), min(int(pos) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def summary(xs: list[float]) -> dict[str, Any]:
    return {
        "n": len(xs), "p50_s": round(pct(xs, 50), 3), "p95_s": round(pct(xs, 95), 3),
        "max_s": round(max(xs), 3), "mean_s": round(statistics.mean(xs), 3),
    }  # fmt: skip


def run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False).stdout.strip()  # noqa: S603
    except Exception:
        return ""


def main() -> int:
    dsn = os.environ.get("CONTEXTFORGE_TEST_DATABASE_URL", "")
    url = os.environ.get("CONTEXTFORGE_TEST_OPENSEARCH_URL", "")
    dbname = psycopg.conninfo.conninfo_to_dict(dsn).get("dbname", "") if dsn else ""
    if not dsn or not url or not str(dbname).endswith("_test"):
        print("refusing: needs CONTEXTFORGE_TEST_DATABASE_URL (a *_test database) and ..._OPENSEARCH_URL")
        return 2
    steady_n, burst_n, target_s = int(os.environ.get("STEADY_N", 40)), int(os.environ.get("BURST_N", 100)), 5.0
    with connect(dsn) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        migrate_up(conn)
    client = OpenSearch(hosts=[url], timeout=10)
    alias = f"cf-test-fresh-{int(time.time())}"
    backend = OpenSearchBackend(client, alias, model_key=MODEL_SPEC.key)
    backend.ensure_index()
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    provider = embedder_provider(settings)
    embedder: OnnxEmbedder = provider.get()  # type: ignore[assignment]
    cfg = OutboxConfig(lease_seconds=6, max_attempts=5, backoff_base_s=0.5, backoff_cap_s=5)
    wcfg = WorkerConfig(batch_size=10, concurrency=1, poll_interval_s=0.1, outbox=cfg, safety_margin_s=1)
    worker = IndexingWorker(dsn, backend, provider, wcfg)
    out: dict[str, Any] = {
        "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "scope": "dedicated *_test database + disposable cf-test-* index; SYNTHETIC documents; REAL model",
        "hardware": {
            "cpu": run(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor(),
            "cpus": os.cpu_count(), "memory_bytes": int(run(["sysctl", "-n", "hw.memsize"]) or 0),
            "platform": platform.platform(), "python": sys.version.split()[0],
        },  # fmt: skip
        "topology": {
            k: client.cluster.health().get(k) for k in ("number_of_nodes", "number_of_data_nodes", "status")
        } | {"opensearch_version": client.info()["version"]["number"], "refresh_interval": "1s",
             "replicas": 0, "shards": 1},  # fmt: skip
        "model": MODEL_SPEC.key,
        "worker": {"batch_size": 10, "concurrency": 1, "poll_interval_s": 0.1, "lease_seconds": 6},
        "target": {"p95_commit_to_searchable_s": target_s, "kind": "local single-node TARGET, not an SLO"},
    }
    thread = threading.Thread(target=worker.loop, daemon=True)
    thread.start()
    try:
        conn = connect(dsn)
        store = RecordStore(conn)

        def visible(token: str, n: int, vec_text: str) -> tuple[float | None, float | None]:
            t_lex = t_vec = None
            q = embedder.embed_query(vec_text).vector
            vq = PublicVectorQuery(vector=tuple(float(x) for x in q), model_key=MODEL_SPEC.key, depth=5)
            start = time.perf_counter()
            while time.perf_counter() - start < 30 and (t_lex is None or t_vec is None):
                if t_lex is None and any(
                    h.title.endswith(f"page {n}")
                    for h in backend.search_public(PublicSearchQuery(text=token, limit=3)).hits
                ):
                    t_lex = time.perf_counter()
                if t_vec is None and any(
                    h.title.endswith(f"page {n}") and h.version_seq >= 1
                    for h in backend.search_public_vector(vq).hits
                ):
                    t_vec = time.perf_counter()
                time.sleep(0.02)
            return t_lex, t_vec

        # ---- warm-up (discarded): model/engine caches, first-write mapping work
        for n in range(1, 6):
            store.apply(draft(n, 1, f"warmup{n}"))
        while Outbox(conn, "m").stats()["queue"]["done"] + Outbox(conn, "m").stats()["queue"]["superseded"] < 5:
            time.sleep(0.1)

        # ---- A: steady low rate, one change per second (each verified for visibility)
        lex: list[float] = []
        vec: list[float] = []
        for i in range(steady_n):
            n = 10 + i
            token = f"steadytoken{i}x"
            store.apply(draft(n, 1, token))
            t_commit = time.perf_counter()
            tl, tv = visible(token, n, f"synthetic freshness page {n} {token}")
            if tl:
                lex.append(tl - t_commit)
            if tv:
                vec.append(tv - t_commit)
            time.sleep(max(0.0, 1.0 - (time.perf_counter() - t_commit)))
        stats_a = Outbox(conn, "m").stats()
        out["steady"] = {
            "workload": f"{steady_n} single-record changes, 1 per second, serial verification",
            "commit_to_lexical": summary(lex), "commit_to_vector": summary(vec),
            "enqueue_to_ack_last_hour": stats_a["enqueue_to_ack_lag_s_last_hour"],
        }  # fmt: skip
        out["steady"]["p95_target_met"] = bool(lex and vec and max(pct(lex, 95), pct(vec, 95)) <= target_s)

        # ---- B: burst of changes then convergence (backlog timeline sampled every 0.25 s)
        for i in range(burst_n):
            store.apply(draft(100 + i, 1, f"bursttoken{i}x"))
        t_burst = time.perf_counter()
        timeline: list[tuple[float, int]] = []
        ob = Outbox(conn, "m")
        while True:
            q = ob.stats()["queue"]
            depth = q["pending"] + q["leased"]
            timeline.append((round(time.perf_counter() - t_burst, 2), depth))
            if depth == 0:
                break
            if time.perf_counter() - t_burst > 120:
                break
            time.sleep(0.25)
        drain_s = time.perf_counter() - t_burst
        backend.refresh()
        s2 = ob.stats()
        out["burst"] = {
            "workload": f"{burst_n} records committed back-to-back, 1 worker",
            "drain_seconds": round(drain_s, 2),
            "throughput_records_per_s": round(burst_n / drain_s, 1),
            "backlog_timeline_s_depth": timeline[:: max(1, len(timeline) // 12)],
            "enqueue_to_ack_last_hour": s2["enqueue_to_ack_lag_s_last_hour"],
            "dead_letters": s2["queue"]["dead"],
        }

        # ---- C: crash recovery. A worker dies mid-burst; leases (6 s) expire; a new worker finishes.
        worker.stop.set()
        thread.join(30)
        for i in range(30):
            store.apply(draft(300 + i, 1, f"crashtoken{i}x"))
        seen = {"n": 0}

        def die() -> None:
            seen["n"] += 1
            if seen["n"] == 8:
                raise SimulatedCrash

        crashed = IndexingWorker(dsn, backend, provider, wcfg, hooks={"before_ack": die})
        t_crash0 = time.perf_counter()
        try:
            crashed.drain()
        except SimulatedCrash:
            pass
        t_crash = time.perf_counter()
        q_after_crash = ob.stats()["queue"]
        survivor = IndexingWorker(dsn, backend, provider, wcfg)
        while True:
            s = survivor.drain()
            q = ob.stats()["queue"]
            if q["pending"] + q["leased"] == 0:
                break
            time.sleep(0.25)
            if time.perf_counter() - t_crash > 120:
                break
        t_done = time.perf_counter()
        backend.refresh()
        from contextforge.search import lifecycle

        rep = lifecycle.validate_generation(store, backend, require_vectors=True)
        out["crash_recovery"] = {
            "workload": "30 changes; worker killed (simulated) while processing the 8th",
            "queue_at_crash": q_after_crash,
            "seconds_from_crash_to_converged": round(t_done - t_crash, 2),
            "lease_seconds": 6,
            "seconds_worker_ran_before_crash": round(t_crash - t_crash0, 2),
            "final_validation_ok": rep.ok, "pg_records": rep.pg_records, "index_docs": rep.index_docs,
            "version_mismatches": rep.version_mismatch, "hash_mismatches": rep.hash_mismatch,
            "dead_letters": ob.stats()["queue"]["dead"],
        }  # fmt: skip
        del s
        out["final_outbox"] = ob.stats()["queue"]
    finally:
        worker.stop.set()
        thread.join(30)
        client.indices.delete(index=backend.index_name, params={"ignore_unavailable": "true"})
    path = Path("ops/measurements") / f"freshness-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(json.dumps(out, indent=2, sort_keys=True))
    print(f"wrote {path}")
    return 0 if out["crash_recovery"]["final_validation_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
