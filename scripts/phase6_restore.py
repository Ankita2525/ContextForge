#!/usr/bin/env python3
"""Phase 6: backup/restore verification to DISPOSABLE targets (never the live ones).

1. PostgreSQL: `pg_dump -Fc` of the experiment authority (container cfx-pg only), restored into a new
   disposable database `cf_restore_public`; verified (public-profile compliance + authority
   fingerprint equality with the live database), then dropped.
2. OpenSearch: filesystem snapshot of the serving index to the experiment repository, restored under
   a different index name with 0 replicas; verified with the SAME corpus-identity gate used for the
   frozen evaluation (authority vs restored index), plus a result comparison, then deleted.

This is data RECOVERY from a backup. It is not replication or failover (that is what the replicas
and the node-loss experiment test), and it does not restore the live system in place.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import psycopg
from opensearchpy import OpenSearch

from contextforge.config import Settings
from contextforge.db.store import RecordStore, connect
from contextforge.evaluation import corpus_identity as ci
from contextforge.profile import verify_public_authority
from contextforge.retrieval.runtime import MODEL_SPEC
from contextforge.search.opensearch_backend import OpenSearchBackend

ROOT = Path(__file__).resolve().parent.parent


def dexec(*cmd: str) -> str:
    # Only the experiment PostgreSQL container, verified by its compose-project label.
    label = subprocess.run(["docker", "inspect", "-f", '{{ index .Config.Labels "com.docker.compose.project" }}', "cfx-pg"], capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603, S607
    if label != "cfx6":
        raise SystemExit("refused: cfx-pg is not an experiment container")
    return subprocess.run(["docker", "exec", "cfx-pg", *cmd], capture_output=True, text=True, check=True).stdout  # noqa: S603, S607


def authority_fp(conn: psycopg.Connection) -> str:  # type: ignore[type-arg]
    recs = ci.eligible_authority(RecordStore(conn))
    return hashlib.sha256("\n".join(ci.authority_lines(recs, MODEL_SPEC.key)).encode()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default="ops/profiles/phase6/public.single.env")
    ap.add_argument("--label", default="single")
    a = ap.parse_args()
    env_file = (ROOT / a.env).resolve()
    if env_file.parent != ROOT / "ops/profiles/phase6" or not env_file.name.startswith("public."):
        print("refused: --env must be an experiment public-profile file")
        return 2
    s = Settings(_env_file=str(env_file))
    assert s.profile == "public" and s.database_url is not None
    dsn = s.database_url.get_secret_value()
    out: dict[str, object] = {"captured_at": datetime.now(UTC).isoformat(timespec="seconds"), "label": a.label}

    # ---------------------------------------------------------------- PostgreSQL
    pg: dict[str, object] = {}
    t = time.perf_counter()
    dexec("pg_dump", "-Fc", "-U", "cfx", "-d", "cf_public", "-f", "/backup/cf_public.dump")
    pg["dump_s"] = round(time.perf_counter() - t, 2)
    pg["dump_bytes"] = int(dexec("stat", "-c", "%s", "/backup/cf_public.dump").strip())
    dexec("psql", "-U", "cfx", "-d", "postgres", "-c", "DROP DATABASE IF EXISTS cf_restore_public")
    dexec("psql", "-U", "cfx", "-d", "postgres", "-c", "CREATE DATABASE cf_restore_public")
    t = time.perf_counter()
    dexec("pg_restore", "-U", "cfx", "-d", "cf_restore_public", "--no-owner", "/backup/cf_public.dump")
    pg["restore_s"] = round(time.perf_counter() - t, 2)
    restored_dsn = dsn.rsplit("/", 1)[0] + "/cf_restore_public"
    with connect(dsn) as live, connect(restored_dsn) as rest:
        pg["records_live"] = RecordStore(live).counts()["total"]
        pg["records_restored"] = RecordStore(rest).counts()["total"]
        pg["profile_problems_restored"] = verify_public_authority(rest)
        pg["authority_sha256_live"] = authority_fp(live)
        pg["authority_sha256_restored"] = authority_fp(rest)
        pg["identical"] = pg["authority_sha256_live"] == pg["authority_sha256_restored"] and pg["records_live"] == pg["records_restored"]
    dexec("psql", "-U", "cfx", "-d", "postgres", "-c", "DROP DATABASE cf_restore_public")
    dexec("rm", "-f", "/backup/cf_public.dump")
    out["postgresql"] = pg

    # ---------------------------------------------------------------- OpenSearch snapshot/restore
    base = s.all_opensearch_urls()[0]
    client = OpenSearch(hosts=[base], timeout=120)
    live_backend = OpenSearchBackend(client, s.opensearch_alias, model_key=MODEL_SPEC.key, generation=s.index_generation)
    physical = live_backend.index_name
    snap = f"snap-{int(time.time())}"
    client.snapshot.create_repository(repository="cfx_repo", body={"type": "fs", "settings": {"location": "/snapshots"}})
    t = time.perf_counter()
    client.snapshot.create(repository="cfx_repo", snapshot=snap, body={"indices": physical, "include_global_state": False}, params={"wait_for_completion": "true"})
    os_: dict[str, object] = {"snapshot_s": round(time.perf_counter() - t, 2)}
    info = client.snapshot.get(repository="cfx_repo", snapshot=snap)["snapshots"][0]
    os_["snapshot_state"] = info["state"]
    os_["snapshot_shards"] = info["shards"]
    restored_alias, restored_name = "cfpub-restored", "cfpub-restored-v3"
    client.indices.delete(index=restored_name, params={"ignore_unavailable": "true"})
    t = time.perf_counter()
    client.snapshot.restore(
        repository="cfx_repo", snapshot=snap,
        body={"indices": physical, "include_global_state": False, "rename_pattern": ".+", "rename_replacement": restored_name,
              "index_settings": {"index.number_of_replicas": 0}, "include_aliases": False},
        params={"wait_for_completion": "true"},
    )  # fmt: skip
    os_["restore_s"] = round(time.perf_counter() - t, 2)
    client.indices.put_alias(index=restored_name, name=restored_alias)
    client.indices.refresh(index=restored_name)
    try:
        rb = OpenSearchBackend(client, restored_alias, model_key=MODEL_SPEC.key)
        with connect(dsn) as conn:
            idy = ci.compute_identity(RecordStore(conn), rb, MODEL_SPEC.key)
        frozen = json.loads((ROOT / "eval/FROZEN.supplement-1.json").read_text())
        os_["restored_index_identity"] = {"authority_sha256": idy.authority_sha256, "index_sha256": idy.index_sha256, "eligible_records": idy.eligible_records}
        fz = frozen["identity"]
        os_["matches_frozen_supplement"] = (idy.authority_sha256, idy.index_sha256) == (fz["authority_sha256"], fz["index_sha256"])
        os_["documents"] = {"live": client.count(index=physical)["count"], "restored": client.count(index=restored_name)["count"]}
        # same BM25 results from the restored copy for a fixed query sample
        qs = [json.loads(ln)["text"] for ln in (ROOT / "eval/queries.jsonl").read_text().splitlines()[:20]]
        same = 0
        for q in qs:
            body = {"size": 10, "query": {"multi_match": {"query": q, "fields": ["title^2", "content"]}}, "_source": False, "sort": [{"_score": "desc"}, {"record_id": "asc"}]}
            la = [h["_id"] for h in client.search(index=physical, body=body)["hits"]["hits"]]
            lb = [h["_id"] for h in client.search(index=restored_name, body=body)["hits"]["hits"]]
            same += la == lb
        os_["bm25_top10_identical_lists"] = f"{same}/{len(qs)}"
    finally:
        client.indices.delete(index=restored_name, params={"ignore_unavailable": "true"})
        client.snapshot.delete(repository="cfx_repo", snapshot=snap)
    out["opensearch"] = os_
    out["not_covered"] = "in-place restore of the serving system, point-in-time recovery, cross-machine restore"
    path = ROOT / f"ops/measurements/phase6/restore-{a.label}.json"
    path.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(json.dumps(out, indent=1, sort_keys=True))
    _ = (os, httpx)
    return 0 if pg["identical"] and os_.get("matches_frozen_supplement") is not False else 1


if __name__ == "__main__":
    raise SystemExit(main())
