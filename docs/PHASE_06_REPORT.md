# Phase 6 report: public-profile isolation, measured performance and a real multi-node experiment

Date: 2026-12-23 (local clock). Implementation agent: Claude Sonnet 5.5. **Status: implemented, measured locally and CORRECTED after Codex's review (hold B1-B4); see "Closure corrections" at the end, which supersedes the statements above where they differ. Phase 6 is uncommitted; nothing was pushed, deployed, exposed or paid for. I did not start Phase 7.**

## Verdict

* A documentation-only **public candidate profile** exists with its own PostgreSQL authority and a physically separate serving index, enforced by configuration, database constraints/triggers and physical content checks (not a filtered alias). It reproduces the frozen eligible-corpus fingerprints exactly (authority `8576c97d…e6e964`, index `5f3c4ca0…dc1ec`, 1,205 sections / 162 documents).
* A bounded **load harness** against the verified HTTP API produced measured results for a single node and a genuine three-node cluster. **All 13 pre-declared SLO targets passed on both topologies**, after the harness exposed and I fixed a real admission-control defect (7% of requests refused at exactly the configured limit).
* A real **three-node OpenSearch cluster** (one primary, two replicas, each copy on a different node) lost the node holding the primary twice (graceful stop, then SIGKILL) under load: **0 failed requests out of 5,363 and 5,331**, primary promoted within the first health sample, cluster back to green ~10-12 s after restart, identical results before and after. An authority (PostgreSQL) outage **failed closed** (806/806 requests during the outage were 503, none served), recovering on the first request after restart. Backup/restore to disposable targets reproduced the frozen identity.
* What this is not: independent hardware (same-machine containers sharing one Mac), whole-system HA (PostgreSQL stays a single authority and a single API process serves), a production load test, or a claim about a free-tier public deployment. Details and limits are in section 8.

## 0. Checkpoint and starting state

* Phase 5 was committed locally as **`9a07cb2`** at your explicit instruction, with path-specific staging (70 paths: `web/` source/tests/lockfile/scripts, docs, `.gitignore`, `.env.example`); scanned for `.env`, tokens, screenshots, `node_modules`/`.next`, logs, the dev DB password and personal data (none). Phase 5 evidence before that: 206 frontend tests, 164/164 live browser checks, 516 unit + 291 integration backend tests. Phase 6 is uncommitted.
* Resources observed first: Docker VM 12 CPUs / 8.3 GB; the dev stack (`contextforge`) used ~1.6 GB, an unrelated project (`escalyn`, never touched) ~0.6 GB; macOS 19.3 GB RAM, 513 GB disk free. The experiment was bounded to PostgreSQL 512 MB + OpenSearch nodes at 1 GB (512 MB heap) each: 3.5 GB for the cluster, 1.5 GB for the single-node profile (run one at a time).
* The development database, index, alias, volumes and frozen artifacts were never modified (read-only observations only): `reconcile --no-repair` before and after: 1,318/1,318 clean; `eval identity` unchanged; frozen files unchanged.

## 1. Isolated public candidate profile (local only)

**Design.** `CONTEXTFORGE_PROFILE=public` changes behaviour at three levels (module `contextforge.profile`, `config.py`, `api/app.py`, `cli.py`):

1. *Configuration (refuses cross-profile mixes at load time):* database name must end `_public`, alias must start `cfpub-`, the development ports 15432/9200 are refused, no GitHub credential may be set; a dev profile refuses those names. Unit-tested.
2. *Authority:* `contextforge profile init` migrates and **locks** the database: a `profile_lock` row, a `CHECK` (`records_public_profile_only`) admitting only corpus `public`, source type `doc_section`, public visibility/access model, no ACL, and `source_key` in the two allowlisted pinned documentation sources; a CHECK on `sync_state`; and triggers that raise on any insert/update in `tenants`, `principals`, `groups`, `group_members`, `sessions`, `access_audit`. `verify_public_authority` re-checks the **physical contents** (a constraint can be dropped; it counts ineligible rows, non-allowlisted sources, non-reviewed rights, tenancy rows, non-allowlisted sync state and that the constraint exists).
3. *Serving index:* `verify_public_index` requires the alias to resolve to exactly one index and counts documents that are not eligible public documentation (must be zero).

The API **refuses to start** unless authority and index pass, readiness re-checks and reports only `public profile verified|check failing` (no corpus names, counts or credentials), the **sandbox routes are not registered** (absent from OpenAPI and 404/405 at the API and at the web proxy), `/v1/public/sources` lists no issue source, and CLI commands that could admit other data (`sandbox`, `session`, `access`, non-docs `ingest`, `db rollback`) are refused; `worker/outbox/index/reconcile/embed/ops` and docs ingestion first verify the authority. `profile build` copies eligible records **read-only from a development database through the normal authoritative write path**, preserving record IDs, content hashes, versions, provenance and licence fields (it refuses unless the source rows are version 1 and active, so frozen identity cannot silently change), plus the two documentation sources' sync state. No issue body, synthetic document, ACL, tenant, session or audit row can reach it.

**Allowlist and rights (unresolved questions kept explicit).** Sources: `gitdocs:fastapi/fastapi` (MIT, pinned commit `7cc661ea2f63…`) and `gitdocs:opensearch-project/documentation-website` (Apache-2.0, pinned commit `08a5949fe06f…`); records carry their attribution and `rights_status=licensed_reviewed`. This is a **local candidate for rights review, not authorization to publish**: trademark/affiliation wording (OpenSearch is an AWS trademark), whether serving excerpts of the OpenSearch documentation from a public host is acceptable, per-page notices, retention of excerpt length, and the unreviewed issue text (excluded entirely) are open for the owner.

**Evidence.**

| Check | Result |
|---|---|
| `profile build` from the dev DB | 1,205 source records, 1,205 inserted (0 other), problems `[]` |
| Worker projection (real model) | 1,205 claimed/done, 0 dead, outbox empty |
| `profile verify`, `reconcile --no-repair` | compliant; 1,205/1,205 clean |
| `eval identity` (single node **and** 3-node cluster) | authority `8576c97d361e9ca0…e6e964`, index `5f3c4ca07944729b…dc1ec`, 1,205 eligible, **equal to `FROZEN.supplement-1.json`** |
| Cross-profile and forbidden-write tests | unit (config refusals, sandbox-route absence, startup refusal, generic readiness, CLI refusals) and **real-service integration** (`tests/integration/test_public_profile.py`: DB refuses issues/sandbox/unlisted sources/tenancy rows; verification detects contents when the CHECK is bypassed; lockdown refuses a database that already holds tenancy rows; build copies only eligible records with identical identity and is idempotent, refuses unlocked targets and renumbered sources; physical index checks; API serves docs, enforces a tombstone before and after projection, reports a foreign index document generically and refuses to start, fails closed with a dead authority) |
| Live browser check (public profile on the cluster) | `npm run smoke:public`: **57/57**: no Sandbox nav/filter/issue wording, source filter offers only documentation, three modes return documentation results, two documentation sources only, readiness generic, `/sandbox` disabled with no token field, `/api/cf/sandbox/*` 404 at proxy and `/v1/sandbox/*` 404/405 at the API, no overflow/console errors in light and dark at 1280 and 390 px |

## 2. Relevance rerun on the isolated documentation corpus

The frozen held-out protocol was re-run unchanged (same 32 held-out queries, model, candidate depth 100, document granularity, RRF k=60) as new, labelled runs; `FROZEN.json`, qrels, queries, the supplement and every earlier run are untouched. No tuning; one run per topology.

| Run (index) | BM25 nDCG@10 / MRR@10 / Recall@10 | Vector | Hybrid |
|---|---|---|---|
| `heldout-final` (original; 1,306 docs incl. 101 issues; 1 node) | 0.7491 / 0.8426 / 0.8747 | 0.7359 / 0.7641 / 0.8736 | 0.7727 / 0.7885 / 0.8908 |
| `heldout-phase6-public-single` (public profile, 1,205 docs; 1 node) | 0.7324 / 0.8254 / 0.8747 | 0.7359 / 0.7641 / 0.8736 | 0.7692 / 0.7828 / 0.8908 |
| `heldout-phase6-public-cluster` (1,205 docs; 3 nodes, 1P+2R) | 0.7324 / 0.8254 / 0.8747 | 0.7359 / 0.7641 / 0.8736 | 0.7692 / 0.7828 / 0.8908 |

Paired bootstrap (hybrid minus comparator, 95% interval, 29 answerable queries): vs BM25 nDCG@10 +0.0367 [-0.051, +0.121] (original +0.0236 [-0.061, +0.107]); vs vector +0.0333 [-0.017, +0.090] (original +0.0368 [-0.014, +0.092]). **Every interval includes zero in every run: there is no evidence of hybrid superiority, and I do not claim any.**

What changed and why (reported exactly, not smoothed):

* **Identity is not the difference.** Eligible-corpus fingerprints are identical to the freeze; the difference is the *retrieval environment*. BM25 statistics (document counts, term frequencies) are shard-wide, and the original index also held 101 issue documents; the documentation-only profile has none, so BM25 scores shift: 37 of 96 query-arm ranked lists differ from `heldout-final` (21 BM25, 15 hybrid, 1 vector), 89/96 metric sets are equal, and the BM25 nDCG@10 aggregate moves from 0.7491 to 0.7324 (hybrid 0.7727 to 0.7692). The vector arm is exactly reproduced (all aggregates equal; the only vector list that differs is `q066`, a no-answer query, the known approximate-HNSW variation after a rebuild).
* **Topology is not a relevance factor here.** Single node vs three nodes (same data, copies on three nodes): 95/96 lists identical, all 96 metric sets and aggregates equal (`eval compare`); the one difference is hybrid for `q066` (no-answer, no metrics). One shard with replicas keeps BM25 statistics identical; shard-count scaling was deliberately not tested.
* Consequence for the record: the public profile is a **new retrieval environment**, not a re-measurement of the original one. The original benchmark remains the frozen reference; do not mix the two columns as if they were the same experiment.

## 3. Load harness, declared targets and results (verified HTTP API)

**Harness** (`src/contextforge/loadtest.py`, `scripts/phase6_measure.py`): closed-loop workers (one HTTP/1.1 connection each) issue seeded, genuine queries (the 66 frozen query texts, a deterministic per-kind sequence identical across topologies; fingerprint recorded, text never stored) against `GET /v1/public/search` (bm25/vector/hybrid, limit 10) and `POST /v1/public/context` (hybrid, 5 items, 2,000-token budget) on the public-profile API (`contextforge serve`, one uvicorn process, `max_concurrent_searches=16`). Each level: 10 s x 2 repeats pooled (c=32: one 10 s run); warm-up 8 s at c=4 (not measured); levels 1/4/8/16/**32** (32 is twice the admission limit, to test shedding). **Percentiles use successful responses only**; failures are counted by class and their latencies reported separately; sample counts accompany every figure and p99 is flagged when n < 100. The client is Python threads on the **same machine** (it shares the CPU). Server-side figures: the response's own `took_ms` and the API's structured request log (route/status/duration only).

**SLO targets, fixed in code before the first trial and never changed** (pass/fail reported): c=1 p95 ≤ 150 ms (bm25) / 250 (vector) / 300 (hybrid) / 400 (context); c=8 hybrid p95 ≤ 1,500 ms, context p95 ≤ 2,000 ms, no 5xx, success rate 100%; c=16 hybrid p95 ≤ 3,000 ms, success rate ≥ 99%, no 5xx; c=32 hybrid sheds load with no 5xx and no client timeouts.

**Defect found by the harness (fixed).** In the first single-node run the c=16 hybrid success rate was **92.6%** (81 refused with 429 of 1,097; bm25 94.4%, vector 93.9%): the API's admission slot was released in dependency teardown *after the response was written*, so a client that issued its next request immediately could be refused by a slot that was merely waiting for teardown (16 clients, limit 16). The slot is now released when the handler finishes; the old artifact is kept as `load-single-before-admission-fix.json`, the target failure is on record, and a regression test runs a **real uvicorn server** (the in-process TestClient cannot reproduce it; the test fails when the fix is reverted, passes with it: 955x200 + 5x429 vs 960x200). After the fix: 0 refusals at c=16 in all four kinds. All results below are post-fix.

Single node (`ops/measurements/phase6/load-single.json`; Apple M3 Pro, 12 CPUs, 19.3 GB; PostgreSQL 16.16 and OpenSearch 2.19.9 1 node, 1 shard, 0 replicas, refresh 1 s, 1 GB container / 512 MB heap; loopback). Client latency of successful requests, ms (p50 / p95 / p99); n = successes:

| kind | c=1 | c=4 | c=8 | c=16 | c=32 (shed) |
|---|---|---|---|---|---|
| BM25 | 52.7 / 72.5 / 110.8 (391) | 52.4 / 72.7 / 86.2 (1,578) | 80.5 / 107.8 / 120.9 (2,043) | 157.5 / 215.4 / 250.5 (2,061) | 238.2 / 324.3 / 360.5 (933 of 2,530; 1,597 x 429) |
| Vector | 41.3 / 53.6 / 60.1 (463) | 61.0 / 89.2 / 119.3 (1,239) | 101.9 / 143.1 / 193.1 (1,525) | 196.8 / 258.3 / 287.8 (1,609) | 312.3 / 456.2 / 637.4 (676 of 1,967; 1,291 x 429) |
| Hybrid | 70.8 / 109.7 / 189.2 (270) | 90.2 / 117.9 / 149.7 (883) | 162.8 / 252.3 / 601.9 (903) | 289.9 / 369.9 / 434.3 (1,109) | 414.3 / 522.6 / 569.5 (529 of 1,698; 1,169 x 429) |
| Context (hybrid) | 66.6 / 75.3 / 83.2 (314) | 93.1 / 114.1 / 123.5 (880) | 157.2 / 200.2 / 222.8 (1,019) | 299.5 / 376.2 / 403.2 (1,076) | 443.2 / 547.3 / 584.1 (524 of 1,292; 768 x 429) |

Goodput saturates at about 100 req/s (BM25), 80 (vector) and 50 (hybrid/context) from c=8 on; achieved concurrency tracked the requested value (mean in-flight 7.96-7.98 of 8, 15.9 of 16, 31.6 of 32). At c=32 the API shed 59-63% of offered requests as **429**s with **zero 5xx and zero timeouts**; failed requests are not in the percentiles above. Server-side view (single run, request log): search 200 p50 106 ms / p95 320 ms (n = 16,513), context p50 164 / p95 427 ms; the 429 path takes ~45 ms. `took_ms` in the response is the handler time (e.g. hybrid c=16 p50 226 ms) vs the client's 290 ms: the difference is HTTP, serialization and threadpool queueing.

**Cold vs warm** (first requests after a fresh API process; sequential): BM25 110 ms then ~70 / 67 / 23 ms; context 86 ms; hybrid 123 ms then 116 / 96 / 102 ms; **vector 539 ms** (first use of the embedding model) then 59 / 59 / 50 ms (cluster run: 399 ms). The embedder is loaded on first semantic use, so the first semantic request pays ~0.4-0.5 s.

**SLO outcome:** single node **13/13 pass** (post-fix); the pre-fix run failed exactly one (c=16 success rate 0.926 < 0.99). Cluster **13/13 pass**.

**Raw-engine comparison (labelled; not a product path):** the same seeded queries as a BM25 `multi_match` straight to OpenSearch with no verification, scope filter, embedding or API: single node p50/p95 2.5 / 3.3 ms at c=1 (n = 3,921) and 3.2 / 6.2 ms at c=8 (n = 19,931); cluster 3.6 / 8.4 ms and 3.7 / 6.3 ms. So the engine is ~5% of the verified API's latency: the API process (Python, JSON, one fresh PostgreSQL connection per verification, the shared-CPU client) dominates, which is why throughput is flat across topologies below.

## 4. Real three-node cluster

* **Topology (from the engine, not assumed):** `cfx-cluster`, three nodes (`cfx-os1/2/3`, roles `dimr`, 512 MB heap, 1 GB container each, explicit `discovery.seed_hosts` and `initial_cluster_manager_nodes`), one index `cfpub-records-v3`: **1 primary shard + 2 replicas, started copies on three different nodes** (1,205 documents in each), refresh 1 s, snapshot repository mounted; cluster green, 3 nodes. Voting quorum of three, so one node can be lost. Same pinned image digest as the dev stack; the API client uses all three endpoints with bounded dead-node retry.
* **Population:** `index create`, `outbox backfill --all`, `worker drain` (2,410 completed events incl. the earlier single-node projection; 0 dead); identity equals the frozen supplement; `reconcile --no-repair` clean.
* **Single-node baseline vs cluster under the same verified workload** (table in section 3 form; `load-cluster.json`): c=1 hybrid 80.4 / 132.9 / 315.3 ms (n = 232) vs 70.8 / 109.7 / 189.2 single; c=8 hybrid 157.1 / 203.2 / 224.3 (n = 1,016) vs 162.8 / 252.3 / 601.9; c=16 hybrid 301.8 / 396.3 / 432.2 (n = 1,062) vs 289.9 / 369.9 / 434.3; goodput at c=16: 52.3 vs 54.7 req/s hybrid, 98.0 vs 102.3 BM25. **No speedup from the extra nodes** (differences are within run-to-run noise), which is the expected result: the bottleneck is the single API process and the shared CPU, not the engine, and a one-shard index with replicas adds availability and read capacity, not single-query speed. The two configurations are not a pure node-count comparison (3x the engine memory and replicas), and I make no scaling claim.

### Fault experiments (real stops, bounded workload, `scripts/phase6_fault.py`)

Workload: hybrid at c=8 for 25 s healthy, the interruption, 40 s down, `docker start`, 45 s more. Times are client-monotonic seconds from workload start; definitions are in the script header and each artifact. The same 24 queries per mode (72 result lists) were compared before and after.

| | Trial 1: graceful stop (SIGTERM) | Trial 2: **abrupt kill (SIGKILL)** |
|---|---|---|
| Node interrupted | `cfx-os1`: held the primary (cluster manager was `cfx-os3`) | `cfx-os3`: held the primary **and was the elected cluster manager** |
| Stop returned at | 25.9 s | 25.5 s |
| Requests / successes / failures | 5,363 / 5,363 / **0** | 5,331 / 5,331 / **0** |
| Longest gap without a success | 0.65 s | 0.35 s |
| Cluster health after the stop | not green 1.0 s after (yellow, 1 unassigned replica, 2 nodes) | not green 1.0 s after (same) |
| Primary promotion | `cfx-os1` to `cfx-os3` within the first health sample (<0.6 s) | `cfx-os3` to `cfx-os1`; cluster manager re-elected to `cfx-os1` |
| `docker start` returned | 66.1 s | 65.8 s |
| Node rejoined (3 nodes) | +9.8 s | +9.8 s |
| Green again | +10.3 s | +11.5 s |
| Success latency p50 / p95 (ms) before / during / after | 157 / 199 / 160 -> 156 / 202 -> 172 / 248 | 157 / 196 -> 160 / 209 -> 171 / 235 |
| Result lists identical after recovery (ordered / sets), 3 modes x 24 | 24/24 in every mode | 24/24 in every mode |
| Final shards | primary on `cfx-os3`, replicas on `cfx-os1/os2`, green | primary on `cfx-os1`, replicas on `cfx-os2/os3`, green |

What the zero-failure result means and does not mean: the API's multi-endpoint client received connection errors from the stopped node and retried on a surviving endpoint (bounded retries, no sniffing), and the engine promoted a replica instantly; two trials of ~40 s each at one concurrency level are a **small sample**, not a measured availability or an SLA, and an in-flight request that straddled the kill would have been retried on another endpoint. Without the multi-endpoint client the API would have failed whenever it picked the dead node; this was designed into the client, not found by luck. A kill that interrupted a *write* to the index (the worker) was not tested.

**Authority outage (PostgreSQL) under load, expected fail-closed (`fault-pg-outage-1.json`):** `cfx-pg` stopped for 10 s (stop returned at 15.4 s, start at 25.7 s). **806 requests failed, all 503; zero successes during the outage and zero results served**; 503 latency p50 106 ms; the first request after restart succeeded (0.01 s); before/after latency unchanged (p50 157 / 159 ms); correctness probes identical. This is the intended behaviour (verification cannot complete, nothing unverified is returned).

**Backup and restore to disposable targets (`restore-single.json`, `restore-cluster.json`):** `pg_dump -Fc` (2.9 MB, 0.45 s) restored into a new database in 0.35 s: **identical authority fingerprint** and profile-compliant; an OpenSearch filesystem snapshot (0.45-0.49 s, 1/1 shards, SUCCESS) restored under another index name with no replicas (0.46-0.52 s): 1,205 documents, **frozen-supplement identity equal**, and 20/20 sampled BM25 top-10 lists identical to the live index; the disposable targets were deleted. This demonstrates data recovery from a backup. It is not replication or failover, did not restore the live system in place, and is not point-in-time recovery.

## 5. Tests and checks (2026-12-23)

| Check | Result |
|---|---|
| `ruff check src tests` / `ruff format --check` | pass / 107 files |
| `mypy` strict | no issues, 55 source files |
| `uv run pytest` | **576 passed** (Phase 5: 516; +60: load harness 21, profile configuration/routes/CLI 22, experiment guards 16, admission regression 1) |
| `scripts/test-integration.sh` (real PostgreSQL + OpenSearch + model) | **301 passed** (Phase 5: 291; +10 public-profile tests, including the API end-to-end) |
| `cd web && npm run check` | lint, `tsc`, **207 tests**, production build pass |
| `npm run smoke` (dev profile, live Chrome, sandbox walkthrough) | **164/164** (rerun after the UI change) |
| `npm run smoke:public` (public profile on the 3-node cluster) | **57/57** |
| Dev corpus before/after | `reconcile --no-repair` 1,318/1,318 clean; `eval identity` unchanged; frozen files and prior artifacts unchanged (`e024f080…`, `a17a0804…`, `742fd8e4…`, `3aa545ab…`) |
| Artifact hygiene | the 10 measurement artifacts contain no query text, no experiment/dev passwords and no credential shapes (scanned); logs stay in git-ignored `data/local/phase6/` |

Mutation-style checks: the admission regression fails when the fix is reverted (shown above). The harness tests pin quantile arithmetic, success-only percentiles, accounting of every issued request (200/429/503/timeout/transport), p99 qualification, determinism, content-free summaries, loopback/dev-port refusal, closed-loop concurrency bounds against a real threaded fake, SLO evaluation and request-log content-freedom.

## 6. Changes to existing behaviour (all tested)

* New settings: `profile`, `opensearch_urls`, `index_shards`, `index_replicas`, `CONTEXTFORGE_ENV_FILE`. Defaults preserve the dev behaviour (`dev`, one URL, 1 shard, 0 replicas).
* `index_body` accepts shards/replicas; the backend applies them only when it creates an index.
* Admission slot released at handler end (behaviour fix, section 3).
* Web UI: with no issue source (public profile) the issue filter/state/wording is not shown and the sources page text no longer mentions issues (207 tests; dev behaviour unchanged, 164/164 smoke).
* No Python source outside the files above, no migration and no dependency changed; `uv.lock` unchanged.

## 7. Operating the profiles (documented in `ops/measurements/phase6/README.md`)

`scripts/exp.sh init|up single|cluster|down|status|node stop|kill|start NAME|destroy --yes` controls only project `cfx6` (refuses a compose override in the environment, any container not in the experiment allowlist or not labelled `cfx6`, and `destroy` without `--yes`); `scripts/public-profile.sh up|down` starts the public API (`:8100`) and web (`:3100`, `CONTEXTFORGE_WEB_PROFILE=public`); env files are generated and git-ignored, `*.env.example` (placeholders) are committed. The drivers refuse env files outside `ops/profiles/phase6/` and any development port.

## 8. Limitations and honest scope

* **Same-machine containers** share one Mac's CPU, memory and disk: the cluster tolerates the loss of a *process*, not of hardware, a zone or the Docker VM. PostgreSQL and the API are single instances; a PostgreSQL outage stops all serving by design. No whole-system HA is claimed.
* **Measurement scope:** one machine, one API process, loopback, security disabled, client threads on the same CPU, closed-loop load, 10 s levels (20 s pooled; c=32 one run), a 66-query workload that repeats (some caching in the OS/engine is possible), no network or TLS, no sustained soak, no variance across days. p99 figures at these sample sizes are indicative (flagged in the artifacts where n < 100). The SLO targets are modest local targets, not product guarantees; "pass" says only that this setup met them.
* **No scaling or speed-up claim** from three nodes; sharding behaviour (multiple primaries, BM25 statistics per shard, HNSW per shard) was not tested.
* **Fault coverage:** two node losses (one graceful, one SIGKILL, each ~40 s) at one workload, one PostgreSQL outage of 10 s, no network partition, no disk-full, no slow-node (gray-failure) case, no failure during worker writes or rebuild, no API-process crash.
* **Ranking:** a new physical index can change approximate vector rankings and, when the corpus composition differs, BM25 statistics (section 2); identity and metric differences are reported separately and the prior hybrid-superiority non-claim stands.
* **Public profile is a candidate**, not authorization: rights and trademark questions in section 1 are open; no endpoint is exposed; GitHub issue text stays local-only and excluded.
* The eventual constrained $0 public demo is a different thing from these local tests. It would need hosting that can run this stack (or a **static, honestly labelled snapshot fallback** of the permitted documentation corpus with a browser-side search if free live hosting is infeasible), a physically separate public index (this profile is the template), identity/network/quota/availability review, and measurement on the real runtime (embedding feasibility in particular: the first semantic request cost 0.4-0.5 s here on an M3 Pro). Nothing about availability, latency or capacity on such a host is established by this phase.

## 9. Hand-off for Codex

1. Reproduce: `scripts/exp.sh init && scripts/exp.sh up single`, then the commands in `ops/measurements/phase6/README.md` (profile init/build/verify, index create, worker drain, identity, held-out, `phase6_measure.py`), then `scripts/exp.sh down single && scripts/exp.sh up cluster` and the cluster/fault/restore commands. Cleanup: `scripts/exp.sh down cluster` (volumes kept) or `destroy --yes` (deletes only `cfx6_*` volumes).
2. Read first: `src/contextforge/profile.py` (the isolation argument), `config.py` (`_check_profile`), `api/app.py` (public-profile gating, admission slot), `src/contextforge/loadtest.py`, `scripts/phase6_fault.py` (timing definitions), then `tests/integration/test_public_profile.py`.
3. Adversarial checks worth repeating: drop the lockdown CHECK and insert a sandbox record into `cf_public`, then `profile verify`; index a foreign document into `cfpub-records` and watch `/readyz` and a restart; set `CONTEXTFORGE_PROFILE=public` with the dev database; run `scripts/phase6_fault.py --scenario node --mode kill` with `--node cfx-os2` (a replica-only node) or on the node the API's first endpoint points to.
4. Owner decisions: whether the documentation corpus (especially the OpenSearch documentation) may be published; whether to accept "pass" on locally declared SLO targets as the Phase 7 baseline; which fallback to plan if free hosting cannot run a vector index and an embedding model.
5. State left behind: dev stack untouched and running; experiment containers (`cfx-*`) stopped with volumes kept (`scripts/exp.sh up` restarts them); no API/web processes; no tokens or sessions; Phase 6 uncommitted at HEAD `9a07cb2`.


---

# Closure corrections (superseding section), 2026-12-23

Codex's review (`docs/PHASE_06_REVIEW.md`) put a **HOLD** on the Phase 6 baseline because the isolation contract was not met. All four blocking findings reproduced; this section reports what was changed, the evidence, and what remains unverified. Where it differs from the sections above, **this section is correct**. The original measurement artifacts are kept under their existing names; the corrected-code measurements are separate `*-rev2` artifacts.

## What was wrong and what changed

| | Finding | Correction (all in `src/`) |
|---|---|---|
| B1 | `verify_public_index` counted through the alias, so a filtered alias hid a synthetic issue; unallowlisted and unreviewed documentation passed; fields incomplete | Resolves the alias to its **physical index** and counts there; rejects alias filter/routing (`alias_filter_or_routing`), a wrong index name (`unexpected_index`), a concrete-index "alias", and any shard that did not answer (`index_shards_incomplete`); a document is eligible only if corpus, visibility, access model, doc-section type, **allowlisted source key with its pinned repo, commit and licence**, `rights_status=licensed_reviewed` all match and it has no ACL; a **missing field** never matches, so it is ineligible. New `verify_endpoints`: every answering configured endpoint must report the same `cluster_uuid` (and the pinned `opensearch_cluster_name` when set); a down endpoint is skipped so failover keeps working, none answering fails. `/readyz`, startup and the CLI use it with the expected physical index name. |
| B2 | A running public API kept serving (HTTP 200) a record that became ineligible after startup, in all three modes and both endpoints | `AuthorityGate(profile="public")` re-checks the profile guard **inside the same verification snapshot** and applies the eligibility predicate to each candidate record **before** snippets, ranking, pagination or evidence. A failed guard returns the generic 503 for the whole surface (no per-record oracle); an ineligible record is suppressed like a stale one. `/v1/public/sources` returns 503 when the profile check fails and lists only allowlisted sync state; the CLI `search`/`context` use the same gate. Dev profile and sandbox paths are unchanged (default `profile="dev"`). |
| B3 | Locked DB accepted unreviewed rights; `build` checked only `["no_profile_lock"]`; verification checked a count and one constraint name; `profile init` exited 0 with problems; CLI guard checked authority only | The CHECK now carries the whole predicate (rights + provenance across source key, source id, repo, pinned commit, source and licence URLs, licence ids) and the sync CHECK the source allowlist. `profile_lock` stores a digest of the policy text and of the actual constraint/trigger/function definitions: a dropped, weakened (same name), not-validated or disabled guard, a missing/invalid lock, a non-`*_public` database or an outdated policy is reported (`constraint_missing`, `trigger_missing_or_disabled`, `guard_changed`, `policy_outdated`, `profile_lock_invalid`, `database_identity`, `schema_outdated`, `provenance_inconsistent`). `apply_lockdown` is atomic, refuses a non-`*_public` database and existing non-eligible rows. `build_public_from`: verifies the **whole target first and attempts no write otherwise**; reads the source in one read-only REPEATABLE READ snapshot; refuses the same server+database (`system_identifier`); refuses a source holding allowlisted records that fail the predicate; copies inside one target transaction rolled back unless the target verifies clean. `profile init` exits non-zero when it cannot lock or verification reports problems. The CLI guard now verifies the physical authority for every datastore-touching command (`worker, outbox, index, reconcile, embed, ops, status, search, context, eval, ingest git-docs`) and, for commands that touch the index, the serving index and endpoint identity; **only** a designated alias and index that do not exist at all may be bootstrapped by `index create`. Also: a documentation record without an explicit `rights_status` is no longer projected into the index as `licensed_reviewed` (it used to be upgraded silently). |
| B4 | `opensearch_urls` skipped the URL validator; libpq URI query overrides moved the effective database | One strict `canonical_http_url` for the single and list settings (no userinfo, query, fragment, path, whitespace, bad port; duplicates and a primary URL not in the list refused). The PostgreSQL URI is parsed by libpq (`conninfo_to_dict`) and compared with the URI view; only `connect_timeout`, `sslmode`, `application_name` are accepted as query parameters; multi-host, `hostaddr`, `service` are refused; the public profile demands explicit host, port and database and refuses `PGHOSTADDR`/`PGSERVICE`/`PGSERVICEFILE` in the environment; the dev/public cross-checks use the **effective** database and port. Validation errors no longer echo their input (`hide_input_in_errors`), and `redacted()` cannot carry credentials. The build compares effective source and target destinations and, server-side, `system_identifier`. |

Stated boundary (also in `profile.py` and ARCHITECTURE_DECISIONS): this enforces the policy against mistakes, drift and bugs and makes violations visible and fail-closed. It does **not** resist a malicious PostgreSQL superuser (who can rewrite the guards together with the recorded digest, or disable triggers per session with `session_replication_role`), an OpenSearch operator replacing documents between two readiness probes (per-request authority verification still re-reads the authority), a compromised host, or give global timing indistinguishability; the profile guard does not check that source-side documents are current; it is a local candidate profile, **not** a public deployment or availability claim.

## Regression and mutation evidence

* Codex's independent tests: `tests/unit/test_phase6_review.py` 3/3 pass; `tests/integration/test_phase6_review.py` 11/11 pass against real PostgreSQL and OpenSearch (before the fix: 3 and 11 failing as reported). None was edited; **only fixtures were repaired** (`tests/helpers.make_doc_stored` now builds internally consistent provenance for an allowlisted `repo`: pinned commit, licence, URLs, ids, reviewed rights; the default `example/docs` stays deliberately non-allowlisted; `test_public_profile.py` fixtures use `repo="fastapi/fastapi"`).
* New unit regressions (`tests/unit/test_phase6_fix.py`, 70): every URL form, secret-echo, effective libpq destination (query overrides, hostaddr, service, options, multi-host, missing explicit host/port/db, env redirection), the eligibility predicate against 16 field mutations, stub-client index/endpoint cases (explicitly labelled test fakes; the real-service counterparts are below), CLI guards for 11 commands with an unverifiable authority.
* New real-service regressions (`tests/integration/test_phase6_fix.py`, 65): lock integrity (7 sabotage cases, weaker constraint of the same name, NOT VALID, non-public database name, non-eligible pre-existing rows), 11 locked-authority rejections, sync-state allowlist, build refusals (5 target sabotages with **zero write attempts asserted**, pre-existing violation, noncompliant allowlisted source records, inconsistent provenance, same database), mid-copy failure and post-verification failure leaving no partial target, read-only source, index checks (routing, filter hiding an issue, 9 field mutations, raw documents lacking each required field, wrong index, endpoint clients with a dead endpoint), the running API with a **forged structural guard** (superuser simulation: weaker constraint + rewritten digest) across 3 modes x 2 endpoints plus no collateral loss for the approved record, whole-surface 503 on a disabled trigger for search/context/sources, gate failure with the lock deleted, the dev gate unchanged, `profile init` exit codes, and the CLI guard on a poisoned index/bootstrap/unlocked authority.
* Mutation checks (fix reverted, tests rerun, file restored byte-for-byte): counting through the alias -> 1 failure (physical-count test); removing the per-record eligibility filter -> 1+ failure; removing the in-snapshot guard -> 3 failures; skipping the target pre-check in build -> 5 failures (the "no write attempted" assertion); disabling the URI-view/override/port checks -> 3 failures. (Disabling only the validator call does not fail, because `_check_profile` repeats the check: deliberate redundancy.) One mutation was **not** discriminating: with the count-through-alias mutation Codex's first test still passes, because the filtered alias is already rejected by the new filter check; the physical-count test is the one that fails.
* **Upgrade path on real data:** `profile verify` against the existing Phase 6 public database before re-locking reported `policy_outdated` (the old lock is no longer accepted); `profile init` then re-applied the stricter CHECK to the **1,205 real records** (constraint validation succeeded: all satisfy the full provenance/rights predicate), and `profile verify` on the 3-node cluster (all endpoints, cluster name `cfx-cluster`, physical index, 1,205 documents) and on the single node returned compliant. Eligible fingerprints unchanged: authority `8576c97d361e9ca0…`, index `5f3c4ca07944729b…`, 1,205 records, `reconcile --no-repair` 1,205/1,205 clean on both.

## Test and check results (after all changes)

| Check | Result |
|---|---|
| `ruff check` / `ruff format --check` | pass / 111 files |
| `mypy` strict | no issues, 55 source files |
| `uv lock --check` | resolved, unchanged (no dependency added) |
| Unit | **649 passed** (576 before; +73: 70 new + Codex's 3) |
| Integration (real PostgreSQL + OpenSearch + model) | **377 passed** (301 before; +76: 65 new + Codex's 11) |
| Frontend `npm run check` | 207 tests, lint, tsc, production build pass (no web change) |
| Dev live browser smoke | 164/164 |
| Public-profile live browser smoke (corrected API) | 57/57 |
| Dev corpus | `reconcile --no-repair` 1,318/1,318 clean; `eval identity` equal to the freeze (`8576c97d…`/`5f3c4ca0…`, 1,205 eligible); FROZEN.json `e024f080…`, qrels `a17a0804…`, queries `742fd8e4…`, supplement `3aa545ab…` unchanged; `git status` for `eval/` shows only new run directories |
| Artifact hygiene | 16 measurement artifacts scanned: no query text, no experiment/dev password, no credential shapes; candidate path scan (62 paths): no env files, tokens, logs, `data/`, screenshots |

Admission regression: `trust_env=False` added to the loopback client of `test_a_client_at_exactly_the_admission_limit_is_never_refused_by_a_slot_awaiting_teardown` (the 960-request assertion and its mutation behaviour are unchanged; environment trust is not disabled anywhere else). It now also passes with a SOCKS/HTTP proxy variable in the environment.

## Measurement corrections

* **The overload refusal range in the original report was too narrow.** At c=32 (twice the admission limit of 16) the post-fix refusal rates were: single node BM25 **63.1%**, vector **65.6%**, hybrid **68.8%**, Context **59.4%**; cluster **63.5%, 66.2%, 66.9%, 60.3%**; the correct range is 59.4-68.8% (not 59-63%). Success latencies exclude refused requests, so the c=32 latency columns describe only the requests that were admitted (about 30-40% of those offered).
* **Corrected-code reruns (same declared protocol and SLO targets; artifacts `load-single-rev2.json`, `load-cluster-rev2.json`).** All 13 declared SLO targets pass on both topologies again. The corrected code is a little slower on the same machine, as expected from one more catalog query and a per-record predicate in every verification snapshot; most of the difference is within the run-to-run noise seen between the two original runs, but I did not measure it with enough repeats to separate the two, and some cells are clearly worse. Client latency of successful requests, p50 / p95 ms (goodput req/s), original -> rev2:

| | c=1 | c=8 | c=16 |
|---|---|---|---|
| single BM25 | 52.7/72.5 (19.5) -> 53.8/65.1 (19.8) | 80.5/107.8 (101.5) -> 88.0/117.5 (91.4) | 157.5/215.4 (102.3) -> 166.7/211.2 (97.2) |
| single vector | 41.3/53.6 (23.1) -> 43.8/49.0 (22.3) | 101.9/143.1 (75.3) -> 106.6/130.9 (73.7) | 196.8/258.3 (79.7) -> 209.1/254.7 (75.8) |
| single hybrid | 70.8/109.7 (13.4) -> 71.3/83.2 (14.5) | 162.8/252.3 (44.8) -> 156.8/188.7 (51.1) | 289.9/369.9 (54.7) -> 302.9/366.0 (52.5) |
| single Context | 66.6/75.3 (15.7) -> 72.2/80.0 (14.5) | 157.2/200.2 (50.5) -> 165.7/200.2 (48.4) | 299.5/376.2 (53.1) -> 319.6/395.6 (49.5) |
| cluster BM25 | 51.6/74.1 (19.9) -> 57.1/71.2 (18.4) | 88.3/126.6 (90.9) -> 92.0/124.0 (87.4) | 164.0/224.9 (98.0) -> 174.1/248.7 (88.3) |
| cluster vector | 41.7/47.1 (23.5) -> 48.2/59.5 (20.1) | 110.5/164.6 (69.1) -> 116.6/205.5 (61.1) | 201.2/250.2 (79.4) -> 220.3/282.6 (71.3) |
| cluster hybrid | 80.4/132.9 (11.6) -> 85.0/129.9 (11.5) | 157.1/203.2 (50.3) -> 182.4/**356.9** (39.1) | 301.8/396.3 (52.3) -> 338.4/427.3 (46.9) |
| cluster Context | 72.1/83.2 (14.4) -> 75.7/85.4 (13.7) | 161.6/210.3 (49.0) -> 169.0/209.3 (47.3) | 310.7/395.7 (51.0) -> 329.4/408.2 (47.9) |

  Goodput at c=16 is 5-10% lower on the single node and 8-12% lower on the cluster (hybrid c=8 on the cluster is the worst cell: -22% goodput, p95 357 ms vs 203 ms). The cluster is therefore not faster than the single node (as before), and the corrected code costs on the order of 5-10% throughput in these runs. The first semantic request after process start still costs 0.4-0.6 s (vector 578 ms single, 545 ms cluster). At c=32 the refusal rates in rev2 are single 69.9/69.8/72.3/68.8% and cluster 73.1/70.7/71.5/69.2% (BM25/vector/hybrid/Context), still with zero 5xx and zero timeouts: more load was shed than in the original runs, consistent with the slower handlers keeping admission slots longer.
* **Fault gates rerun on the corrected code** (cluster, hybrid c=8, bounded workload, same definitions; artifacts `fault-node-primary-kill-rev2.json`, `fault-node-primary-stop-rev2.json`, `fault-pg-outage-rev2.json`): SIGKILL of the node holding the primary (`cfx-os1`, primary moved to `cfx-os3`): 5,039/5,039 requests succeeded, longest gap 0.44 s, not green for 0.97 s, node rejoined +10.0 s, green +10.6 s; graceful stop of the primary-holding node (`cfx-os3`): 4,958/4,958, longest gap 0.26 s, rejoin +9.8 s, green +11.0 s; result lists identical before/after for 24 queries x 3 modes in both. Authority outage (10 s): 831 of 2,673 requests failed, **all HTTP 503**, no success during the outage, first success 0.08 s after restart, correctness identical afterwards. Original artifacts (`fault-node-primary-1`, `-kill-2`, `fault-pg-outage-1`) are unchanged. As before, these are single trials of ~40 s: not an availability figure.
* **Held-out protocol rerun on the corrected cluster** (`eval/runs/heldout-phase6-rev2-public-cluster`, a new immutable run, no tuning): 96/96 rankings and metrics identical to `heldout-phase6-public-cluster`, aggregates equal (BM25 0.7324, vector 0.7359, hybrid 0.7692 nDCG@10). The earlier conclusions stand: the public-corpus BM25/hybrid aggregates differ from `heldout-final` because the index no longer contains the 101 issues; no hybrid-superiority claim.
* **Restore on the corrected code** (`restore-cluster-rev2.json`): the PostgreSQL dump restores to an identical fingerprint, profile problems `[]`, snapshot SUCCESS, restored index equals the frozen supplement, 1,205/1,205 documents, 20/20 BM25 lists identical.

## Still unverified or out of scope

* Per-request enforcement was exercised through the real API with a **forged structural guard** and disabled/missing guards; I did not test a malicious superuser who also bypasses triggers via `session_replication_role`, nor concurrent guard tampering during an in-flight request (a request that verified just before tampering is served; the window is the snapshot latency).
* `endpoint_clients` identity checking was exercised against a real cluster with one live and one dead endpoint; a **second, different real cluster** was not started (the cross-cluster mismatch is covered only with labelled stub clients).
* The corrected-code performance cost (5-10% goodput) comes from single 20 s pooled runs per cell; it is a direction, not a precise number. No new multi-node scaling, shard, partition, gray-failure or write-path-failure experiment was run.
* `profile verify`/readiness check content with full-table scans on a ~1,200-row database; its cost on a larger corpus was not measured and readiness may need caching or sampling there.
* Still local only: no hosting, no public endpoint, no rights/trademark decision (open questions in section 1 above), and no production-readiness claim.

## State left behind

Experiment containers (`cfx-*`) stopped, volumes kept (the single-node and cluster indices and the re-locked `cf_public` database are intact); no API/web processes; no tokens or sessions; development stack and `escalyn-*` untouched; nothing committed or pushed (HEAD `9a07cb2`); Phase 7 not started.
