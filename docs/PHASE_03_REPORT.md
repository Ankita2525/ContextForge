# Phase 3 report: reliable incremental indexing

Date: 2026-12-23 (local clock). Implementation agent: Claude Sonnet 5.5. **Status: implemented and verified locally; awaiting Codex's independent review. Phase 3 is uncommitted; nothing was pushed or deployed.** I did not start Phase 4.

## Verdict

Every Phase 3 deliverable was built and exercised on the real pinned Docker stack: the evaluation-corpus prerequisite, a transactional outbox, a durable leased worker, version-consistent projection, reconciliation, serialised incremental synchronisation, metrics and failure-recovery tests. 379 unit and 170 integration tests pass (up from 346 and 100); lint, format, mypy and the lock check are clean; the frozen held-out evaluation still reproduces all 96 ranked lists and every metric.

What this does **not** establish: the public search still does not verify results against the authority (Phase 4), so indexing is *eventually consistent* with a measured, non-guaranteed window; there is no scheduler or always-on daemon (syncs and the worker are commands); no multi-node, load, hosted or HA evidence exists; the deletion semantics were verified on controlled simulated snapshots, not on a new live upstream revision. The gate is not self-declared closed.

## 0. Baselines and preservation

* `5b0edc0` Phase 1 and `d70ac4b` Phase 2 baseline commits (local only, no remote). Before `d70ac4b` I inspected all 86 candidate paths and scanned them for secrets/personal data/weights/downloaded text (none).
* The development corpus was preserved: 1,205 documentation sections and 101 issues, identical fingerprints (see §1), 1,306/1,306 verified by a read-only reconcile before and after, the owner's other containers and PostgreSQL untouched.
* Migrations 0001–0003 are untouched (checksums verified by the runner); 0004 is additive.

## 1. Benchmark reproducibility correction (Phase 2 closure item 1), done first

**Gap:** the original freeze copied a fingerprint saved in `sync_state` and only collected parent IDs, so a section changed under an unchanged parent/checkpoint, or an index that drifted from PostgreSQL, could pass; run metadata hard-coded `opensearch_nodes: 1`.

**Implemented** (`evaluation/corpus_identity.py`, wired into `eval run`):

* **Authority fingerprint** over the eligible records (public, active `doc_section`), sorted by record ID: record ID, source ID, parent document, `version_seq`, content hash and the embedding *input fingerprint recomputed from the text* (so it is reproducible without the model).
* **Index fingerprint** from an independent scan of the live index: ID, `version_seq`, engine `_version`, content hash, embedding model and fingerprint.
* **Consistency checks** (any failure raises `CorpusDrift`, no fingerprint is produced): serving alias resolves to exactly one index; every eligible record exists exactly once in the index with matching version/engine version/hash/model/fingerprint; no extra eligible-scope documents; the embedding cache row is current.
* **Run gate:** identity before and after the run (a corpus that changes during evaluation invalidates the run); comparison with the latest supplemental freeze; actual cluster topology read from the cluster (nodes, data nodes, status, shards, version).
* **Supplemental freeze** `eval/FROZEN.supplement-1.json`, captured 2026-12-23T04:26:55Z and **explicitly labelled as captured after the original held-out run and after Codex's revalidation** (it did not exist when the original freeze or run were made). Authority `8576c97d…e964`, index `5f3c4ca0…c1ec`, 1,205 eligible records / 162 documents, model `bge-small-en-v1.5@5c38ec7c405e+r1`.
* **Preserved:** `FROZEN.json` (`e024f080…`), `qrels.jsonl` (`a17a0804…`), `queries.jsonl` (`742fd8e4…`) and all existing run artifacts are byte-identical (hashes checked after the work).

**Evidence**

| Check | Result |
|---|---|
| Held-out reproduction through the new gate (`heldout-supplement-1-repro`, unchanged settings) | 96/96 ranked lists, 96/96 metric sets, aggregates equal (`eval compare`) |
| Same, re-run after all Phase 3 code changes and a live source refresh (`heldout-phase3-recheck`) | 96/96, 96/96, aggregates equal |
| Authority fingerprint reproduced **from the pinned snapshots alone** in an isolated scratch database (no model, no index) | equal to the supplement (`8576c97d…`), 1,205 = 1,205 records; scratch DB dropped |
| Gate regression tests on a disposable database and index (10 integration tests) | changed eligible record under an unchanged sync checkpoint → fails (with and without re-projection); tampered hash, deleted document, stray document, wrong vector model, alias detached → each fails; corpus changed mid-run → run invalidated; issues/restricted documents cannot move the identity; identity reproducible from the snapshot in a fresh database |

Limitation: the supplement is post-hoc by construction. If the live corpus later changes, reproduce in an isolated profile (separate database/alias populated from the pinned manifests) instead of overwriting a freeze.

## 2. Transactional outbox (migration `0004_outbox_worker`)

* **Table `index_outbox`**: identity `UNIQUE (record_id, version_seq, reason)` with reason `change|backfill|reconcile` and event type `upsert|tombstone|access_change`; `status` `pending|leased|done|superseded|dead`; `attempts`, `next_attempt_at`, `lease_owner`, `lease_token` (fencing), `lease_expires_at` (database clock), `claimed_at`, `completed_at`, `last_error_code` (short code), `terminal_reason`; CHECK constraints tie lease fields to the `leased` state and require a reason for terminal rows. **No text, credentials or vectors** (a test asserts the columns and values).
* **Same-transaction emission** inside `RecordStore.apply` / `tombstone`; a duplicate, stale or conflicting input creates no event; a visibility/ACL change is its own `access_change` type. Tests prove rollback atomicity in both directions: a failing insert of the event leaves no record, no history row and no event; a failing update/tombstone leaves the previous version in place.
* **Bootstrap/backfill:** the migration enqueues a `backfill` event only for records whose recorded projection is not current (set-based, idempotent). Records recorded as projected are **not** assumed correct: `contextforge reconcile` verifies them against the live index (on the real corpus: 1,306/1,306 verified; the migration itself created 0 events there). `records.indexed_index` records which generation holds `indexed_version_seq`; existing rows stay `NULL` (= unknown) until a verified projection or reconcile sets it. `outbox backfill --all` re-queues every current version on demand.
* **Retention:** `outbox prune --older-than-days N` deletes only `done`/`superseded` rows, in bounded batches; pending, leased and dead rows are never pruned. The table is a derived work log: the authority is `records`, and `reconcile` can always regenerate work. There is no scheduler: pruning is a command.
* **Down migration** drops only the derived queue and the two bookkeeping columns; the upgrade of a populated database (backfill of exactly the unprojected rows, IDs/hashes/versions/checkpoints unchanged, idempotent re-run) is integration-tested.

## 3. Durable worker (`worker.py`, `outbox.py`)

**Claim:** one statement, `FOR UPDATE SKIP LOCKED` over due `pending` rows and rows whose lease expired (database clock), bounded batch, strictly increasing fencing token per claim, exclusion of records that currently have a live lease elsewhere; claiming commits immediately so **no row lock or transaction is held** while embedding or writing. An expired lease whose attempts are exhausted becomes a dead letter instead of being claimed again.

**Per record:** fresh server-side authority read → current version projected (events are only a trigger; events newer than the authority are dead-lettered as `event_ahead_of_authority`) → vector (below) → shared generation lock, alias check → index write (engine external version = `version_seq`) → fenced ack.

**Fencing:** ack/retry/dead/release require `status='leased' AND lease_token = mine`; an ack also requires the lease to be unexpired by the database clock, and updates bookkeeping and coalesces older events in the **same** transaction. An expired owner cannot ack, retry, dead-letter, release or change bookkeeping (tests, including a real slow worker whose late ack is refused after a second worker finished the job). Bookkeeping only moves forward on ack; reconciliation lowers it only by compare-and-set on the value it observed.

**Coalescing/superseded semantics:** the worker projects the current version V whatever the claimed event said. The claimed event is `done` if its version is V, otherwise `superseded`; other pending events of that record at versions ≤ V become `superseded` in the same transaction as the ack, i.e. only after the durable write of V. Nothing is acknowledged before the index write succeeded.

**Outcomes:** `INDEXED`/`DUPLICATE` (identical version **and** hash **and** vector fingerprint) → ack. `STALE` (index ahead of authority) and `CONFLICT` (same version, different hash or vector) are not retryable → dead letter (`index_ahead_of_authority`, `index_conflict_requires_repair`) for reconcile/rebuild. Engine/network errors → retry with exponential backoff `min(cap, base·2^(n−1))` with **downward** jitter (never exceeds the cap), capped attempts, then a durable dead letter (`max_attempts:<code>`). `outbox requeue` is the explicit, bounded, filterable retry path. Graceful shutdown (SIGINT/SIGTERM): the record in progress finishes, unstarted claims are released with no attempt consumed.

**Tombstones** are versioned documents with empty title/content and no vector; the worker never issues an engine delete, so the engine's delete-version expiry cannot revive old content, and rebuilt generations carry them. Tests: late/duplicate/reordered events cannot undo a tombstone; replaying an old upsert at the authority is `STALE` (no event); a rebuilt generation holds the tombstone and the engine refuses an attempted version-1 write; a tombstone document lost out-of-band is detected by reconcile and re-projected *from the authority*; a genuinely newer source revision restores a record as a new version (older revisions stay stale).

**Closure item 2 (embedding races and partial projection):**

* `RecordStore.save_embedding` is now a single guarded statement: it stores only if the record is still at exactly that `version_seq`/`content_hash` in the authority **and** an existing row is not for a newer version, and returns whether it stored. A test proves a slowly computed old vector cannot replace a newer one in either order; a worker test proves a vector that became stale during inference is discarded (`vectors_discarded_stale`) and the new version is projected with the *new* text's vector.
* The worker never indexes an active record on a vector index without its current vector: with no embedder, a missing model, or an embedder for another model it retries (or dead-letters on a model mismatch) and writes nothing. The legacy manual `index sync --allow-missing-vectors` path remains but is labelled; its output is detected by reconcile as `vector_mismatch`, a same-version external-version write cannot "enrich" it (the worker reports `index_conflict_requires_repair`), and the designed repair is a rebuild into a **new physical generation** (`index rebuild --generation 2`, validated before the alias moves; worker and API then use `CONTEXTFORGE_INDEX_GENERATION=2`). The duplicate rule was tightened accordingly (a same-version, same-hash document with a missing/different vector is a conflict, never a duplicate), covered by unit, mutation and integration tests.

**Generation fencing** (`search/lifecycle.py`): `validate → publish → reconcile` and rollback hold a PostgreSQL advisory lock **exclusively**; workers hold it **shared** only for one write+ack (never across inference). Consequences, all tested: a worker stands down (releasing claims without consuming an attempt) while an operation holds the lock; publication waits for in-flight writes and raises `GenerationBusy` if they do not finish; a change that lands during the (lock-free) build is caught by validation and the build repeats; events committed after validation wait in the outbox and are projected into whatever generation is serving; a worker bound to a no-longer-serving generation fails closed (`generation_changed`) instead of writing. This is explicit serialisation plus reconciliation, **not** a cross-store atomic transaction.

## 4. Incremental synchronisation and reconciliation

* **Serialisation:** runs of one source take a session-level advisory lock (a concurrent run is refused immediately with nothing written); the checkpoint is saved by **compare-and-swap** on `sync_state.revision` (`CheckpointConflict` for a stale writer); a watermark can never move backwards (`_refuse_regression`). Tested with real concurrent runs.
* **GitHub:** the Phase 1 contract (bounded newest-window bootstrap, `since` = completed-listing watermark, `resume.after` cursor, failed/rate-limited runs keep the committed checkpoint) is preserved. New: **replay overlap**. GitHub pages an ascending, mutable listing by position, so an issue updated mid-run can shift later items across a page boundary already passed. Every run therefore starts from the *previous* watermark (`replay_from`), so an item skipped in one run is listed again in the next (duplicates are idempotent). Tested: an item skipped in run 1 is recovered by run 2. **Residual risk:** the same boundary slip in two consecutive runs; exact paging would need keyset pagination (not built). Malformed items are skipped and counted; a listing, a 404 or a failed run never tombstones anything (tested for dropped issues, repository 404 and a mid-run 500).
* **Reconciliation** (`reconcile.py`, `contextforge reconcile`): bounded (`--limit`), resumable (`next_after`, `--after`), idempotent. `missing`/`stale` → verified current-version events; `hash_conflict`, `engine_version`, `vector_mismatch`, `tombstone_mismatch`, `scope_mismatch` → reported as *requires rebuild* (a retry cannot fix them); `ahead` and `unexpected` (documents newer than, or unknown to, the authority) → quarantined in the report, **never overwritten or deleted**. `--verify` re-scans after repair. Real-engine tests cover every class, resumability, idempotence, and bookkeeping correction without overwriting a newer worker ack.
* **Pinned-documentation deletions** (`ingest git-docs --reconcile-deletions`): tombstones only records absent from a **complete, strictly newer, licence-verified** snapshot, at the snapshot commit time (so ordering and restore work like any source change). Guards, each tested: older or equal-time snapshots refused; truncated/section-capped pages refuse the pass; pages that were unreadable, oversize, non-UTF-8 or symlinked are *unknown*, not deleted (`deletion_withheld`); a circuit breaker refuses to remove more than 25% of a source's active records (deletes nothing, does not advance the checkpoint; an explicit override exists); a licence change refuses before anything happens; a later snapshot restoring a page is a legitimately newer revision. **Labelled limitation:** no new reviewed live revision exists (the pins are unchanged), so this was proven on **controlled simulated snapshots** (real local git repositories written by the tests), kept entirely separate from the genuine corpus.

## 5. Operations

* **Metrics (local CLI only):** `contextforge ops status` / `worker status`: queue depth by state, oldest pending/due age, expired leases, open events with attempts/errors, dead letters by reason (≤10 reasons), completed in the last hour, enqueue→ack lag p50/p95, projection coverage (`projected_current` of `records`), per-source `since_last_success_s` and *newest ingested source change age* (explicitly upstream activity, not our delay), checkpoint revision, actual topology. Worker batch stats (claimed/done/superseded/retried/dead/lease_lost/released, embed and index milliseconds, error counts by code) are returned and logged as structured, redacted lines. **No record IDs, text or high-cardinality labels**; the public API exposes none of it (a test asserts that the public routes and OpenAPI contain no queue/worker terms and that the route set is exactly healthz/readyz/search/sources).
* **Runbook** (also in the README): start `worker loop` (or `drain` from cron); stop with SIGTERM (finishes the record, releases claims); worker crash → leases expire and the next claimer redoes the work idempotently; engine outage → retries, then dead letters, then `outbox requeue` once healthy; suspected drift or a restored database → `reconcile` (`--no-repair` to look), a worker for what it enqueued, `index rebuild --generation N` for *requires rebuild*; backup: PostgreSQL only (the index and the embedding cache are derived and rebuildable: `embed run` + `index rebuild`).
* **Freshness target (an explicit target, not an SLO):** p95 *commit → searchable* ≤ 5 s for a single-record change on the local single-node stack with one worker at ≤ 1 change/s. It is measured by `scripts/measure-freshness.sh`, which uses only the dedicated test database and a disposable index, **synthetic labelled documents and the real embedding model**, and writes a content-free artifact (`ops/measurements/freshness-20261223T045325Z.json`).

| Measurement (2026-12-23, Apple M3 Pro, 12 CPUs, 19.3 GB; PostgreSQL 16.16; OpenSearch 2.19.9 single node, 1 shard, 0 replicas, `refresh_interval` 1 s, status green; 1 worker, batch 10, poll 0.1 s) | Result |
|---|---|
| Steady, 40 single-record changes at 1/s: commit → BM25-visible | n=40, p50 0.964 s, p95 1.012 s, max 1.029 s |
| Steady: commit → k-NN-visible | n=37 (3 probes not in the top 5 among near-duplicate synthetic documents, excluded), p50 0.968 s, p95 1.015 s |
| Steady: enqueue → acked (database clock) | p50 0.091 s, p95 0.281 s |
| Target (p95 ≤ 5 s) | met in this workload; dominated by the 1 s index refresh |
| Burst, 100 records committed back-to-back | drained in 3.10 s (32 records/s, embedding included), backlog 94 → 0 monotonically, enqueue → ack p50 0.82 s, p95 2.67 s, 0 dead letters |
| Crash: worker killed (simulated) while processing the 8th of 30 changes, lease 6 s | 3 leased + 20 pending at crash; fully converged 6.05 s later (≈ lease expiry); 175/175 records validated, 0 version/hash mismatches, 0 dead letters |

**Measured eventual-consistency window (not a guarantee):** with a worker running and the engine healthy, a committed change was searchable ≈ 1 s later (p95 1.0 s, max 1.03 s, n = 40); under a 100-record burst up to ≈ 3 s; after a worker crash ≈ one lease period. If no worker runs, or an event is dead-lettered, the window is unbounded until an operator acts. **Until Phase 4 the public API serves whatever the index holds, so a changed or deleted record can be served inside that window; there is no instant revocation or security guarantee.** *Source-update lag* (how long after an upstream change a sync notices it) is a separate quantity bounded by how often a human or timer runs the sync; it was not measured, and scheduled syncing is not real time. Concurrency was 1 worker (2 in the convergence test), synthetic text of ~60 words, no hybrid-query load.

## 6. Tests and checks

| Command | Result (2026-12-23) |
|---|---|
| `uv lock --check` | passes (59 packages; no new dependencies in Phase 3) |
| `uv run ruff check src tests` / `ruff format --check` | pass / 76 files formatted |
| `uv run mypy` (strict) | no issues, 39 source files |
| `uv run pytest` | **379 passed** (Phase 2: 346) |
| `scripts/test-integration.sh` | **170 passed** (Phase 2: 100), real PostgreSQL 16.16 + OpenSearch 2.19.9 + real model, dedicated `contextforge_test` and `cf-test-*` indexes |

New coverage (all against the real services unless noted): outbox emission/rollback/claim concurrency (8 concurrent claimers over 240 events: no double claim), lease expiry, fencing, exhausted attempts, crash after claim, retry/backoff, dead-letter/requeue, coalescing, forward-only bookkeeping, enqueue/prune/stats, source lock and CAS; worker end-to-end over every change kind; crash before write, between write and ack, after claim, and a **real `SIGKILL` of a worker process** between write and ack; engine outage (a client pointed at a closed loopback port) → backoff → dead letter → requeue → recovery; transient failure; out-of-order/duplicate events; tombstone/late-event/restore/engine-expiry semantics; stale embedding race; no partial semantic projection; generation lock behaviours; concurrent writers + two workers with no lost update; graceful shutdown; a **Hypothesis permutation test** over random changes, tombstones, worker batches, crashes and lease expiries (each example on a fresh index) asserting that the final index equals the authority and no deleted record resurfaces; reconcile classes; deletion semantics; GitHub non-deletion; replay overlap (unit); backoff bounds (property test); public-surface leakage. **Mutation checks:** removing the fencing-token guard fails two fencing tests; making a vector-less same-version document a "duplicate" fails the legacy-partial-projection test; a crude mutation that disabled the embedding-write statement (it also broke the SQL, so this shows broad coverage of that path, not that each of its two guards is individually pinned) failed 23 worker tests. Each of the two guards (authority version/hash check; no overwrite of a newer row) independently rejects the stale-vector scenario, so neither is separately proven by a test: that is a known gap. No assertion was relaxed to pass; where a test expectation was wrong (e.g. drain retried after a 10 ms test backoff) the test was corrected and the reason is in the diff.

## 7. Real-data state and live observations

* Before and after: 1,205 documentation sections + 101 issues = 1,306 records, 0 tombstoned, 0 conflicts, alias → `contextforge-records-v3` (v2 kept), `projected_current` 1,306, outbox empty, evaluation corpus identity unchanged and equal to the supplement.
* **Live bounded refresh** (opt-in, unauthenticated, 4 of 60 requests): run 1 (incremental, 2 requests): 7 items seen, 6 pull requests skipped, 1 issue = an unchanged duplicate; watermark `2026-12-21T21:10:06Z → 2026-12-22T21:11:45Z`, `replay_from` recorded, revision 1; **no outbox event** (nothing changed upstream). Run 2: HTTP 304 via the stored ETag (0 items), checkpoint unchanged. So the real source showed **no new or updated issue** in this window; no updates were fabricated. The incremental path with real changes was therefore exercised by the controlled tests and measurement, not by live data.
* Worker on the real stack: `worker run-once` on an empty queue claimed 0; `reconcile` repair mode corrected generation bookkeeping on all 1,306 rows (no record changed) and `--verify` was clean.

## 8. Findings during development (all fixed)

* `DUPLICATE` could previously mean "same version and hash but no vector": a partial semantic projection would have been acknowledged. Now vector-aware.
* A same-version defect cannot be repaired by an external-version write, and the index name had only one slot per schema version: added addressable generations.
* An alias swap racing a worker write could leave the new generation stale with no pending event: added the generation lock and a validate-under-lock / repeat-build flow.
* The worker did not classify a raw engine connection error raised by its alias check: now retried as `BackendUnavailable`.
* `reconcile_projection` could overwrite bookkeeping a worker had just advanced: now compare-and-set on the observed value.
* GitHub's positional paging can skip an item across a page shift: replay overlap added (mitigation, not an exact fix).
* Test-design errors found and corrected: `drain` retrying within one call, a 3-attempt budget exhausted by three deliberate failures, incorrect expected version numbers after a restore, and a measurement probe that cannot find near-duplicate synthetic documents in a top-5 k-NN list (reported, not hidden).

## 9. Known limitations and blockers

* **No authority verification yet (Phase 4):** stale or deleted content can be served during the window above.
* **No scheduler/daemon:** the worker and syncs are commands; pruning is a command; `worker loop` is not supervised.
* **Lease must exceed batch time:** there is no heartbeat; the worker stops starting new records near expiry and releases the rest, but a single record that stalls beyond the lease can be reprocessed (safely, idempotently) by another worker. The generation lock is a *session* advisory lock held across one index write (a network call), so a stalled engine delays alias operations until they time out with `GenerationBusy`.
* **Per-record ordering at claim time is best-effort** (live-lease exclusion); correctness rests on external versions and authority re-reads, not on ordering. Concurrency was tested with up to 8 SQL claimers, 2 workers and 3 writers, not at scale.
* **GitHub replay overlap** reduces but does not eliminate paging skips; deletion reconciliation covers pinned snapshots only and was verified on controlled snapshots, not a new live revision; the pins and licence claims are unchanged.
* **Measurements** are single-node, security-disabled, loopback, synthetic text, one worker, refresh 1 s; they say nothing about production load, other hardware, a hosted free tier, or availability. Hybrid-query latency under write load was not measured.
* The legacy `index sync --allow-missing-vectors` path still exists (manual, labelled; flagged by reconcile). Model weights, snapshots and the judging pool remain git-ignored.
* The supplemental freeze is post-hoc; GitHub Actions has still never run.

## 10. Hand-off

1. Codex: re-run `scripts/dev-up.sh && scripts/test-integration.sh`, `contextforge reconcile --no-repair`, `contextforge eval identity`, and `contextforge eval run --split heldout --run-id <new>` followed by `contextforge eval compare heldout-final <new>`; read `ops/measurements/*.json` and optionally re-run `scripts/measure-freshness.sh` (dedicated test DB only).
2. Owner decisions: whether to commit Phase 3 (uncommitted), whether syncs/worker should get a scheduler before Phase 4, and whether keyset pagination for GitHub is worth building.
3. The stack was left running with the alias on `contextforge-records-v3`, an empty outbox and no API or worker process. `docker compose down` stops it (`-v` deletes data).
