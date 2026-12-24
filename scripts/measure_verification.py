#!/usr/bin/env python3
"""Measure the latency of fresh authority verification on a local workload.

SCOPE AND SAFETY: runs ONLY against the dedicated ``*_test`` PostgreSQL database (its public
schema is wiped, like the integration suite) and a disposable ``cf-test-*`` index that is deleted
afterwards. Documents are SYNTHETIC; embeddings use the REAL pinned model. The artifact written to
``ops/measurements/`` holds timings, counts, configuration and hardware only: no text, IDs or tokens.

WHAT IS MEASURED: for each mode, the end-to-end retrieval latency of the verified path
(candidates -> verification snapshot -> ranking, in-process, excluding HTTP) and the
verification step alone, plus the same query's candidate-collection time. The "overhead" is the
verification step; the baseline is candidate collection (the Phase 3 path minus any authority
check). One sequential pass and one 8-thread pass. It is NOT a load test, not a hosted-service
measurement and says nothing about other hardware, data sizes or concurrency levels.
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from opensearchpy import OpenSearch

from contextforge.access.authority import AccessAuthority
from contextforge.access.scope import SearchScope
from contextforge.config import Settings
from contextforge.db.migrate import migrate_up
from contextforge.db.store import RecordStore, connect
from contextforge.domain import RecordDraft, SourceType, Visibility
from contextforge.retrieval.online import VerifiedRetriever
from contextforge.retrieval.runtime import MODEL_SPEC, embedder_provider
from contextforge.retrieval.service import RetrievalRequest, RetrievalService
from contextforge.retrieval.verify import AuthorityGate
from contextforge.sandbox import simulator
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.worker import IndexingWorker, WorkerConfig

TENANT = "bench-synthetic"
WORDS = ("deployment rollback canary latency database cache queue worker scheduler budget incident "
         "review release migration index search vector tenant policy group access audit").split()  # fmt: skip
QUERIES = ["deployment rollback procedure", "cache outage root cause", "scheduler queue migration",
           "release review checklist", "database migration index", "access policy audit group",
           "worker latency budget", "vector search tenant"]  # fmt: skip


def pct(xs: list[float], q: float) -> float:
    s = sorted(xs)
    pos = (len(s) - 1) * q / 100
    lo, hi = int(pos), min(int(pos) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def stats(xs: list[float]) -> dict[str, Any]:
    return {"n": len(xs), "p50_ms": round(pct(xs, 50), 2), "p95_ms": round(pct(xs, 95), 2),
            "max_ms": round(max(xs), 2), "mean_ms": round(statistics.mean(xs), 2)}  # fmt: skip


def sh(cmd: list[str]) -> str:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=10, check=False
        ).stdout.strip()  # noqa: S603
    except Exception:
        return ""


def allowed(who: str, n: int) -> bool:
    """Independent oracle for the workload below (does not use the production policy)."""
    m = n % 10
    if m < 5:
        return True  # tenant-visible
    return {"u1": m == 5, "u2": m in (6, 7), "u3": m in (8, 9)}[who]


def doc(n: int, vis: Visibility, acl: tuple[str, ...]) -> RecordDraft:
    body = " ".join(WORDS[(n * 7 + i * 3) % len(WORDS)] for i in range(70))
    return RecordDraft(
        source_id=f"sandbox_doc:bench/d{n}", source_key=f"sandbox:{TENANT}",
        source_type=SourceType.SANDBOX_DOC, source_url=f"https://sandbox.contextforge.invalid/{TENANT}/d{n}",
        title=f"[SYNTHETIC] benchmark document {n}", content=body,
        source_updated_at=datetime(2026, 1, 1, tzinfo=UTC), source_version="v1", corpus_id=TENANT,
        visibility=vis, acl_principals=acl, repository_license_spdx="LicenseRef-synthetic-sandbox",
        repository_license_url="https://sandbox.contextforge.invalid/LICENSE",
        attribution="SYNTHETIC benchmark data",
    )  # fmt: skip


def main() -> int:
    dsn = os.environ.get("CONTEXTFORGE_TEST_DATABASE_URL", "")
    url = os.environ.get("CONTEXTFORGE_TEST_OPENSEARCH_URL", "")
    dbname = psycopg.conninfo.conninfo_to_dict(dsn).get("dbname", "") if dsn else ""
    if not dsn or not url or not str(dbname).endswith("_test"):
        print(
            "refusing: needs CONTEXTFORGE_TEST_DATABASE_URL (a *_test database) and ..._OPENSEARCH_URL"
        )
        return 2
    n_docs, n_req = int(os.environ.get("DOCS", 600)), int(os.environ.get("REQUESTS", 120))
    with connect(dsn) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        migrate_up(conn)
    client = OpenSearch(hosts=[url], timeout=30)
    backend = OpenSearchBackend(
        client, f"cf-test-verify-{int(time.time())}", model_key=MODEL_SPEC.key
    )
    backend.ensure_index()
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    provider = embedder_provider(settings)
    try:
        conn = connect(dsn)
        store, access = RecordStore(conn), AccessAuthority(conn)
        access.ensure_tenant(TENANT, "Benchmark tenant (synthetic)")
        for p in ("u1", "u2", "u3"):
            access.ensure_principal(TENANT, p, p)
        for g in ("g1", "g2"):
            access.ensure_group(TENANT, g, g)
        access.add_member(TENANT, "g1", "u1")
        access.add_member(TENANT, "g2", "u2")
        for n in range(n_docs):  # 50% tenant-visible, 30% group ACL, 20% single-user ACL
            m = n % 10
            if m < 5:
                d = doc(n, Visibility.TENANT, ())
            elif m < 8:
                d = doc(n, Visibility.RESTRICTED, ("group:g1",) if m == 5 else ("group:g2",))
            else:
                d = doc(n, Visibility.RESTRICTED, ("user:u3",))
            store.apply(d)
        w = IndexingWorker(dsn, backend, provider, WorkerConfig(batch_size=50, concurrency=1))
        t0 = time.perf_counter()
        w.drain()
        project_s = time.perf_counter() - t0
        backend.refresh()
        tokens = {p: access.issue_session(TENANT, p, 3600).token for p in ("u1", "u2", "u3")}
        gate = AuthorityGate(dsn, 3000)
        retr = VerifiedRetriever(RetrievalService(backend, provider), gate)
        raw = RetrievalService(backend, provider)
        out: dict[str, Any] = {
            "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "scope": "dedicated *_test database + disposable cf-test-* index; SYNTHETIC documents; REAL model",
            "hardware": {
                "cpu": sh(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor(),
                "cpus": os.cpu_count(),
                "memory_bytes": int(sh(["sysctl", "-n", "hw.memsize"]) or 0),
                "platform": platform.platform(),
                "python": sys.version.split()[0],
            },  # fmt: skip
            "topology": {
                "opensearch_version": client.info()["version"]["number"],
                "number_of_nodes": client.cluster.health().get("number_of_nodes"),
                "shards": 1,
                "replicas": 0,
                "refresh_interval": "1s",
            },  # fmt: skip
            "model": MODEL_SPEC.key,
            "workload": {
                "documents": n_docs,
                "principals": 3,
                "queries": len(QUERIES),
                "requests_per_mode": n_req,
                "candidate_depth": settings.candidate_depth,
                "page": "limit 10, unit=document",
                "initial_projection_s": round(project_s, 1),
            },  # fmt: skip
            "assumptions": [
                "authority and engine on loopback, same host",
                "no result cache",
                "one fresh PostgreSQL connection per verification",
                "in-process (no HTTP/TLS), single node, security disabled",
            ],  # fmt: skip
        }
        res: dict[str, Any] = {}
        checked, bad = [0], [0]
        for mode in ("bm25", "vector", "hybrid"):
            req_of = lambda q, m=mode: RetrievalRequest(
                text=q, mode=m, unit="document", limit=10, depth=settings.candidate_depth
            )  # type: ignore[arg-type]  # noqa: E731
            for q in QUERIES:  # warm-up (model, JIT, caches): not measured
                retr.search(req_of(q), "sandbox", tokens["u1"])
            total, verify, collect, suppressed, returned = [], [], [], 0, 0
            for i in range(n_req):
                q, who = QUERIES[i % len(QUERIES)], ("u1", "u2", "u3")[i % 3]
                p = gate.resolve_session(tokens[who])
                t = time.perf_counter()
                raw.collect(req_of(q), SearchScope.for_principal(p))
                collect.append((time.perf_counter() - t) * 1000)
                r = retr.search(req_of(q), "sandbox", tokens[who])
                total.append(r.timings_ms["total"])
                verify.append(r.timings_ms["verify"])
                suppressed += r.suppressed
                returned += len(r.hits)
                bad[0] += sum(
                    not allowed(who, int(h.record.draft.source_id.rsplit("/d", 1)[1]))
                    for h in r.hits
                )
                checked[0] += len(r.hits)
            res[mode] = {"verified_path_total": stats(total), "verification_step": stats(verify),
                         "candidate_collection_only": stats(collect),
                         "mean_suppressed_per_request": round(suppressed / n_req, 2),
                         "mean_results_per_request": round(returned / n_req, 2)}  # fmt: skip
        out["sequential"] = res
        # 8 concurrent clients, hybrid
        lat: list[float] = []
        errors: list[str] = []
        lock = threading.Lock()

        def client_loop(k: int) -> None:
            try:
                for i in range(n_req // 4):
                    who = ("u1", "u2", "u3")[(i + k) % 3]
                    r = retr.search(
                        RetrievalRequest(
                            text=QUERIES[(i + k) % len(QUERIES)],
                            mode="hybrid",
                            unit="document",
                            limit=10,
                            depth=settings.candidate_depth,
                        ),
                        "sandbox",
                        tokens[who],
                    )
                    with lock:
                        lat.append(r.timings_ms["total"])
            except Exception as exc:  # noqa: BLE001
                errors.append(type(exc).__name__)

        threads = [threading.Thread(target=client_loop, args=(k,)) for k in range(8)]
        t0 = time.perf_counter()
        for t in threads:
            t.start()
        for t in threads:
            t.join(300)
        wall = time.perf_counter() - t0
        out["concurrent_hybrid_8_clients"] = {**stats(lat), "wall_s": round(wall, 2),
                                              "throughput_rps": round(len(lat) / wall, 1), "errors": errors}  # fmt: skip
        out["authorization_check"] = {
            "oracle": "independent of the production policy (derived from the generated ACL pattern)",
            "results_checked": checked[0], "violations_observed": bad[0],
        }  # fmt: skip
        path = Path("ops/measurements") / f"verification-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
        print(json.dumps(out, indent=2, sort_keys=True))
        print(f"wrote {path}")
        return 1 if errors or bad[0] else 0
    finally:
        client.indices.delete(index=backend.index_name, params={"ignore_unavailable": "true"})


if __name__ == "__main__":
    raise SystemExit(main())
