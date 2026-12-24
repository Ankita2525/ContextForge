# Phase 6 measurement artifacts

Small, content-free, machine-readable results from the isolated **experiment profile** (compose project
`cfx6`; see `ops/profiles/phase6/compose.yaml` and `scripts/exp.sh`). They contain counts, timings,
configuration and hardware only: no query text, document text, tokens or identities (a test asserts the
harness summaries are content-free). Raw API logs stay in the git-ignored `data/local/phase6/`.

| Artifact | Produced by | What it is |
|---|---|---|
| `load-single-before-admission-fix.json` | `scripts/phase6_measure.py --label single` | single-node serving index, API as first measured; kept because it exposed the admission-slot defect (c=16 refused 7% of requests) |
| `load-single.json` | same, after the fix | single-node serving index, current code |
| `load-cluster.json` | `--label cluster` | same workload against the 3-node cluster (1 primary + 2 replicas) |
| `raw-engine-*.json` | `scripts/phase6_raw_engine.py` | OPTIONAL, labelled raw-engine BM25 arm without verification (not a product path) |
| `fault-node-*.json` | `scripts/phase6_fault.py --scenario node` | `docker stop` of the node holding the primary under load, then restart |
| `fault-pg-*.json` | `--scenario pg` | `docker stop` of the experiment PostgreSQL (authority) under load: expected fail-closed |
| `restore-*.json` | `scripts/phase6_restore.py` | `pg_dump`/`pg_restore` and OpenSearch snapshot/restore to disposable targets, identity-verified |

## Reproduce (from the repository root; needs Docker, the cached model and the dev corpus read-only)

```bash
scripts/exp.sh init                                   # git-ignored credentials + env files
scripts/exp.sh up single                              # PostgreSQL :25432 + one OpenSearch node :29200
export CONTEXTFORGE_ENV_FILE=ops/profiles/phase6/public.single.env
.venv/bin/contextforge profile init                   # migrate + lock the database into the public profile
CF_DEV_SOURCE_DSN=<read-only dev DSN> .venv/bin/contextforge profile build --source-env CF_DEV_SOURCE_DSN
.venv/bin/contextforge index create && .venv/bin/contextforge worker drain
.venv/bin/contextforge profile verify && .venv/bin/contextforge eval identity
.venv/bin/contextforge eval run --split heldout --run-id heldout-phase6-public-single
.venv/bin/python scripts/phase6_measure.py --label single --env ops/profiles/phase6/public.single.env
scripts/exp.sh down single && scripts/exp.sh up cluster
export CONTEXTFORGE_ENV_FILE=ops/profiles/phase6/public.cluster.env
.venv/bin/contextforge index create && .venv/bin/contextforge outbox backfill --all && .venv/bin/contextforge worker drain
.venv/bin/python scripts/phase6_measure.py --label cluster --env ops/profiles/phase6/public.cluster.env
.venv/bin/python scripts/phase6_fault.py --scenario node --label node-1
.venv/bin/python scripts/phase6_fault.py --scenario pg --label pg-1 --down-s 10
.venv/bin/python scripts/phase6_restore.py --env ops/profiles/phase6/public.cluster.env --label cluster
scripts/exp.sh down cluster                           # stop; `scripts/exp.sh destroy --yes` deletes the cfx6 volumes
```

The scripts refuse any env file outside `ops/profiles/phase6/`, any development port (8000, 3000, 9200,
15432) and any container that is not an experiment container of project `cfx6`.

## Declared SLO targets (fixed before the first trial; see `scripts/phase6_measure.py`)

These are modest local targets for this machine and workload, not guarantees, and were never adjusted.

| Target | Single node | 3-node cluster |
|---|---|---|
| c=1 p95 BM25 <= 150 ms | pass (72.5) | pass (74.1) |
| c=1 p95 vector <= 250 ms | pass (53.6) | pass (47.1) |
| c=1 p95 hybrid <= 300 ms | pass (109.7) | pass (132.9) |
| c=1 p95 context <= 400 ms | pass (75.3) | pass (83.2) |
| c=8 hybrid p95 <= 1,500 ms; success rate 100%; no 5xx | pass (252.3) | pass (203.2) |
| c=8 context p95 <= 2,000 ms | pass (200.2) | pass (210.3) |
| c=16 hybrid p95 <= 3,000 ms; success rate >= 99%; no 5xx | pass (369.9; 100%) | pass (396.3; 100%) |
| c=32 hybrid: no 5xx and no timeouts (load is shed with 429) | pass | pass |

13 of 13 targets pass on both topologies. The first single-node run (`load-single-before-admission-fix.json`) failed
the c=16 success-rate target (0.926) because of the admission-slot defect described in `docs/PHASE_06_REPORT.md`;
the targets were not changed, the defect was fixed and the run repeated.

## Other artifacts

| File | Produced by | What it shows |
|---|---|---|
| `load-cluster.json` | `phase6_measure.py --label cluster` | same workload on the 3-node cluster (1 primary + 2 replicas) |
| `raw-engine-single.json`, `raw-engine-cluster.json` | `phase6_raw_engine.py` | labelled raw BM25 comparison arm (no API, no verification) |
| `fault-node-primary-1.json` | `phase6_fault.py --scenario node` | graceful stop of the node holding the primary under hybrid c=8 |
| `fault-node-primary-kill-2.json` | `phase6_fault.py --scenario node --mode kill` | SIGKILL of the primary-holding (and cluster-manager) node |
| `fault-pg-outage-1.json` | `phase6_fault.py --scenario pg --down-s 10` | authority outage, fail-closed 503s then recovery |
| `restore-single.json`, `restore-cluster.json` | `phase6_restore.py` | pg_dump/restore and OpenSearch snapshot/restore into disposable targets, identity gate |

## Corrected-code artifacts (closure of the Codex review)

The `*-rev2` artifacts were produced after the closure corrections (per-request public-profile policy, physical index and endpoint verification). The originals are kept unchanged for comparison.

| File | What it is |
|---|---|
| `load-single-rev2.json`, `load-cluster-rev2.json` | the same declared protocol and SLO targets on the corrected code (13/13 pass on both) |
| `fault-node-primary-kill-rev2.json`, `fault-node-primary-stop-rev2.json` | SIGKILL / graceful stop of the primary-holding node, corrected code |
| `fault-pg-outage-rev2.json` | authority outage, corrected code (fail-closed 503) |
| `restore-cluster-rev2.json` | PostgreSQL and snapshot restore, corrected code |

`profile init` must be re-run once on a database locked by the first Phase 6 build (verification reports `policy_outdated` until it is). Set `CONTEXTFORGE_OPENSEARCH_CLUSTER_NAME` (`cfx-single` / `cfx-cluster`) to pin the expected cluster identity.
