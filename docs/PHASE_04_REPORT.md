# Phase 4 report: verified access, synthetic enterprise sandbox and Context API

Date: 2026-12-23 (local clock). Implementation agent: Claude Sonnet 5.5. **Status: implemented and verified locally; awaiting Codex's independent review. Phase 4 is uncommitted; nothing was pushed or deployed. I did not start Phase 5 (no UI).**

## Verdict

> **Superseded in part by the review-remediation addendum at the end of this report (section 13).** Codex's independent review found four real defects after the original 746 tests passed; they are fixed there, with 805 tests now passing. Where this original text and section 13 disagree (the `results_bounded`/`incomplete` semantics, the Context budget accounting, the exception-logging policy, the "no gap found" sentence below and the test counts), section 13 is authoritative.

Every Phase 4 deliverable was built and exercised against the real pinned stack (PostgreSQL 16.16, OpenSearch 2.19.9, the real BAAI/bge-small-en-v1.5 model, the real worker): tenancy and document-level ACLs with database-level guards, server-resolved demo identity, **fresh authority verification of every result in BM25, vector and hybrid mode on every route (public search, sandbox search, both Context routes and the CLI)**, an isolated synthetic sandbox with before/after scenarios, and a token-budgeted Context API. 479 unit and 267 integration tests pass (Phase 3: 379 / 170); lint, format, strict mypy and the lock check are clean.

The security result is stated as **zero observed authorization violations in the enumerated scenarios (section 6)**. It is not a proof, and these limits are explicit: demo-only identity (no IdP); a documented race window after the verification snapshot; no knowledge of source-side changes before a sync; shared-index statistics and timing are not claimed indistinguishable; one benchmark side-effect of the shared index (section 8) that I report rather than hide. The sentence "no security gap was found" in the original report was wrong: Codex's review found one response-metadata leak (section 13, finding 1) and three further defects. No gap was waived; the items in section 10 are scope limits and trade-offs, listed for Codex to judge.

## 0. Baseline and preservation

* Phase 3 was committed locally as `7075074` before any Phase 4 change (48 candidate paths scanned for secrets, the database password, weights, `.env`, downloaded text and personal data; none). Phase 4 is **uncommitted**.
* Migrations 0001-0004 are byte-identical (checksums verified at startup). 0005 is additive.
* Genuine corpus: 1,205 documentation sections + 101 issues = 1,306 public records, unchanged; `eval identity` equals the dated supplement before and after (authority `8576c97d…e6e964`, index `5f3c4ca0…dc1ec`, 1,205 eligible, 162 documents); `reconcile --no-repair` before seeding: scanned 1,306, ok 1,306, no findings. `FROZEN.json`, `qrels.jsonl` and `queries.jsonl` keep SHA-256 prefixes `e024f080…`, `a17a0804…`, `742fd8e4…`.
* After the opt-in sandbox seed the development stack holds 1,318 records (1,306 public + 12 SYNTHETIC) in one index; all 1,318 projected; outbox empty; alias `contextforge-records-v3`; no API/worker process running; demo sessions revoked and token files deleted. The owner's other databases/containers were not touched.

## 1. Threat model

| Actor / event | Assumption |
|---|---|
| Client (public or holder of a demo token) | **Untrusted.** May send any query, header, body field, token string, rate. |
| Forged scope | Cannot reach the scope builder: there is no request field for tenant/role/group/corpus, extra JSON fields are rejected, the public routes never read credentials. |
| Session | A demo token is a 256-bit bearer secret; it may be unknown, expired, revoked, replayed after revocation, or belong to a deactivated principal. |
| OpenSearch index | **A candidate source that may be stale, partially projected, or tampered.** It is never the policy authority. |
| Source documents | Untrusted *data*; never instructions. Rendered only from authority rows, HTML-escaped. |
| PostgreSQL authority, API/worker processes, loopback datastores | **Trusted boundary.** Compromise of these is out of scope. |
| Source systems (external) | Changes there are only known after a verified sync; **no instant external revocation is claimed.** |
| Out of scope (not claimed) | SSO/IdP, multi-node HA, DoS resistance, side-channel or timing indistinguishability, hosted/TLS deployment, real customer/employee data (none exists anywhere in this project). |

## 2. Consistency contract (I1-I8, as implemented)

* **I1** Every returned hit belongs to the principal's authorized corpus; the public scope only returns active public records. Enforced four times: engine prefilter, raw-hit scope re-check (a hit outside the requested scope fails the whole response closed), the authority policy, and database CHECKs on what can be stored where.
* **I2** Every returned title, snippet, URL, version and licence field is rendered from the authority row that matched the candidate's `version_seq` and content hash at the verification snapshot. Index-supplied text is never used.
* **I3** A revocation (session, principal, group membership, ACL, deletion) that **commits before the verification snapshot** suppresses the document despite index lag.
* **I4** A committed deletion suppresses the record; older/replayed events are STALE at the authority and cannot resurrect it (tombstones are versions).
* **I5** Duplicate/reordered events converge (Phase 3 machinery, unchanged and re-run); same version + different hash is a conflict.
* **I6** If verification cannot complete (database error, deadline, lock timeout, no database configured, session no longer valid) the request fails closed: 401/503, never lexical or unverified results.
* **I7** No result cache. Two principals and two consecutive requests are verified independently.
* **I8** Denied, deleted, stale and absent documents are externally indistinguishable **in response shape and metadata**: no total, candidate count, hidden-rank gap, denied ID/title/snippet, per-denial count or engine diagnostic is exposed. Ranking *scores* and timing are not claimed indistinguishable (section 10).

**What `verified_at` means.** It is `clock_timestamp()` evaluated by the first statement of a `REPEATABLE READ, READ ONLY` transaction, the statement that establishes the snapshot. Every transaction that committed before that statement began is visible to the identity resolution and the record reads (they use the same snapshot); none committing afterwards is. `verified_at` lags the snapshot by the execution time of that one statement. **After the snapshot ends the result may change** (a revocation committing before the response is delivered is not seen by that response; the next request sees it). That window is bounded by verification-plus-assembly latency (tens of ms measured) and is not closed.

## 3. Schema (migration `0005_tenancy_access`)

* `tenants` (`synthetic` forced true; `public` forbidden as an id), `principals` and `groups` keyed `(tenant_id, id)`, `group_members` (history kept; unique current membership; composite foreign keys so a cross-tenant membership is unrepresentable), `sessions` (token **hash** only, shape-checked as 64 hex; `expires_at <= issued_at + 24 h` as a CHECK), `access_audit` (no tokens).
* `records`: `visibility ∈ {public, tenant, restricted}`; `access_model ∈ {public, tenant, acl}` and must match visibility; `source_type` gains `sandbox_doc|ticket|message`; **a public record exists only in corpus `public`; corpus `public` holds only `github_issue`/`doc_section`; an ACL exists only on `restricted` records; each ACL entry must match `^(user|group):…$`** (an immutable SQL function backs the CHECK). An empty restricted ACL is legal and grants nobody.
* Upgrade safety: refuses atomically if a restricted record exists under the legacy placeholder access model (none is ever produced by a connector); existing rows are byte-identical after up/down/up (integration test). `down` drops the new tables/constraints and **fails atomically while any non-public or sandbox record exists**.
* Index mapping: **unchanged** (it already carried `corpus_id`, `visibility`, `access_model`, `acl_principals`); no index schema bump or generation rebuild was needed. New sandbox documents are projected by the existing worker (`access_change` events for ACL/visibility changes).
* Limitation: records have no foreign key to `tenants` (PostgreSQL has no conditional FK and `public` is not a tenant); a record in a tenant-less corpus is simply unreachable because no principal can hold that tenant.

## 4. Session policy (demo only)

`cfs_` + `secrets.token_urlsafe(32)` (256 random bits), shown **once** by `contextforge session issue` (stdout alone, or a `0600` exclusive-create file in git-ignored `data/local/tokens/`), stored only as SHA-256, TTL 60 s-24 h (CLI cap `SANDBOX_SESSION_MAX_TTL_S`, DB hard limit 24 h), revocable per session or per principal, invalidated by deactivating the principal; every failure cause returns the same `401` body; malformed tokens are rejected before any lookup. No token appears in a URL, log, error, list output, fixture or Git (tests assert this, including that `session list` shows neither token nor hash, and that the CLI has no `--token` option and disables argparse abbreviation). Sessions are **not** an IdP: no rotation, MFA, device binding or per-client rate limiting.

## 5. What was built

* `access/` policy (the single pure decision), scope (a frozen, server-built `SearchScope`; no constructor from request strings), tokens, authority (operator-side directory/session/membership operations).
* `retrieval/verify.py` (the gate: `resolve_session` for candidate scope, then `verify` in one snapshot), `retrieval/online.py` (`VerifiedRetriever`: scope → candidates → verify → rank/collapse/paginate over verified candidates), `retrieval/context.py` (estimator, budget planning), `retrieval/snippet.py` (query-aware snippets from authority text), `api/views.py`.
* Backend: scope-aware query builders (public scope produces exactly the Phase 1-3 filters, so the benchmark queries are unchanged), per-hit scope re-validation, candidate identity claims (`content_hash`, `corpus_id`).
* API: `search/2` (breaking, versioned: removes `total`, `total_relation`, `candidate_counts`, `candidate_depth`, `index`, engine timings; adds `verification`, `count`, `has_more`, `results_bounded`), `/v1/sandbox/search`, `/v1/public/context`, `/v1/sandbox/context` (`context/1`). Readiness now requires the authority database.
* CLI: `sandbox seed|status|matrix|scenario`, `session issue|revoke|revoke-principal|list`, `access member-add|member-remove|principal-(de)activate`, `context`, and `search` now goes through the verified path.
* Synthetic simulator: 12 documents, tickets and messages across two tenants (`.invalid` URLs, `LicenseRef-synthetic-sandbox`, `SYNTHETIC` attribution), five reversible scenarios, all through real authoritative writes and the outbox.
* Context API budget: deterministic *estimated tokens* (heuristic documented in README/`context.py`; **not** an LLM tokenizer), fixed per-item metadata allowance, greedy in rank order, truncation at word boundaries, items that cannot fit are skipped and counted (verified items only), plus a hard serialized-byte cap that drops trailing items and refunds their tokens.

## 6. Evidence: invariant → test matrix (zero observed violations in the tested scenarios)

Real PostgreSQL + OpenSearch + worker unless marked *(unit fake)*. Counts are collected test cases (parametrized cases counted separately).

| ID | What is tested | Cases |
|---|---|---|
| I1 | every persona (7 principals, 2 tenants) × BM25/vector/hybrid sees only what the policy allows, and k-NN returns exactly that set; the engine prefilters before verification in the lexical and k-NN arms; the same natural IDs and a colliding principal name in two tenants never cross; public search never returns sandbox data even with a valid sandbox token, and a sandbox session never receives public documents; a token cannot verify another tenant's scope; DB CHECKs for every storage rule (sandbox type in `public`, public record in a tenant, mismatched access model, ACL on a non-restricted record, malformed ACL principal); forged query/header/body/group inputs change nothing *(unit fake)* | 21 persona×mode cases + 6 targeted integration tests + 8 unit tests |
| I1 (tamper) | the index claims wider access (tenant instead of restricted), a different hash / version / source id / corpus (4 kinds, each checked in 3 modes for the owning and another tenant), planted title/content/script text; a hit outside the requested scope fails the whole response closed | 6 integration tests (4 parametrized) |
| I2 | text, title, URL, attribution and snippets come only from the authority; stale content is withheld and new text appears only after projection; version and hash are checked independently | 5 integration + 4 unit |
| I3 | session revoked / group removed / ACL changed / document deleted **between candidate fetch and verification** (barrier hook before the snapshot), at gate level and over HTTP in 3 modes; the next request after a post-snapshot revocation denies | 7 integration |
| I4 | a deletion committed before verification wins over a stale index; a replayed older upsert and a queued old outbox event cannot resurrect it; delete/restore scenarios | 5 integration + the Phase 3 tombstone suite |
| I5 | unchanged Phase 3 suites (outbox, worker, reorder/duplicate, crash, real `SIGKILL`, Hypothesis permutation) | all 170 Phase 3 integration tests pass |
| I6 | PostgreSQL unreachable → 503 for public and sandbox × search/context × 3 modes; a blocked `records` table (`ACCESS EXCLUSIVE` lock) times out within the deadline; a verification that misses its deadline discards its result; no database configured fails closed; engine and authority outages look the same to the client *(unit fake)* | 3 parametrized (12 requests) + 2 + unit 6 |
| I7 | a change between two identical requests is seen immediately; two principals get independent views; a revoked token is refused on the third request | 2 integration + 2 unit |
| I8 | a denied and a deleted/absent document yield identical stripped responses (3 modes; search and context); no `total`/counts in any response; ranks dense; pagination walks exactly the verified set; readiness, sources, OpenAPI and error paths hold no sandbox identity or counts; tokens and query text never in logs or bodies | 3 + 2 integration + unit 4 |
| Randomized | 3 fixed seeds × 40 random steps (edits, ACL/visibility changes, deletes, restores, group add/remove, deactivate/activate, projections); after **every** step every persona in every mode is compared with an independent oracle read from the raw tables, with the index stale and projected; k-NN must equal the oracle after projection | 3 runs, 0 violations |
| Workload | 3,600 returned results over 360 verified requests (3 modes, 3 principals, 600 documents) checked by an oracle independent of the production policy | 0 violations |
| Mutations | skipping the authorization decision → 7 integration failures; ignoring `version_seq` → 1 integration + 1 unit failure; ignoring the hash → 1 + 1; dropping the engine ACL prefilter → 37; dropping the tenant check on the snapshot principal → **0 failures at first, a real test gap, closed by `test_a_token_cannot_verify_a_scope_built_for_another_tenant` and re-verified** | 5 checks |

Other Phase 4 evidence: migration up/down/refusal/idempotence (6 tests), session lifecycle, TTL bounds, group history, seed idempotence, five scenarios × apply/recover, role-matrix oracle = policy, CLI token handling (7), real-model sandbox retrieval (3 tests with natural-language paraphrases through the real embedder), Context budget properties under hostile Unicode (Hypothesis, hundreds of generated cases per property), snippet injection safety, concurrent verifiers while writers edit/change groups.

Phase 4 test totals: **+100 unit, +97 integration** (479 unit, 267 integration = **746 tests, all passing**, 2026-12-23).

## 7. Evidence: stale-index window and live smoke (real data, dev stack)

Live API on loopback (`contextforge serve`, now stopped), real public documentation and the synthetic sandbox, demo tokens in `0600` files (deleted afterwards), hybrid mode:

* Public search of genuine documentation works; a public query for sandbox-only wording returns **only** genuine public documents, even sent with a valid sandbox token. No token and a well-formed unknown token both return 401.
* `what caused the cache cluster outage`: alice (incident-response) gets the confidential postmortem first; dana, bob and the *other tenant's* alice do not.
* Context API (alice, budget 400): `used 398 / 400`, 1 item truncated, 3 verified items omitted for budget, `incomplete: true`, only synthetic-labelled citations; public context (budget 600) used 519.
* Group removal: bob loses the project ticket on the next request with **no reindex**; recovery restores it immediately.
* ACL narrowed at the source: **not yet projected → denied; projected → denied** (the stale index still offered it; verification suppressed it). ACL widened/restored: **not yet projected → still denied** (the index's old ACL excludes it); **projected (+ the engine's 1 s refresh) → visible**. So a *narrowing* is immediate and a *widening* waits for projection; both are the safe direction. Deletion: hidden immediately, stays hidden after projection, restore + projection brings it back. (A first manual attempt appeared to fail because the query ran inside the 1 s index-refresh window; I re-ran it with the refresh accounted for and reported both.)
* No `cfs_` token and no query text appears in the server log.

## 8. Evidence: benchmark preservation, and a finding

* Query/qrels/freeze files unchanged; `eval identity` equals the dated supplement with the sandbox seeded (the identity covers only eligible public documentation sections).
* **Finding:** BM25 statistics are shard-wide, so the 12 synthetic documents sharing the serving index reorder near-ties. Held-out run on the shared dev index (`heldout-phase4-shared-index`): **96/96 metric sets and all aggregates identical, 90/96 rankings identical**; the 6 differences are at ranks 5-9 (one set change at rank 8 of a BM25 list). This is the "shared index statistics" effect, observed. In response `eval run --split heldout` now **refuses a shared index** (it counts non-public documents in the alias) unless `--allow-shared-index` is passed, and records `shared_index` in the run.
* Reproducible protocol `scripts/eval_isolated.py` (public-only mirror from PostgreSQL + cached embeddings, normal identity gate, then deleted): `heldout-phase4-isolated` → aggregates equal, all BM25 rankings identical, **94/96** rankings identical; the two differences are the *approximate* vector and hybrid rankings of `q066`, a no-answer query (no relevance metrics). A rebuilt HNSW graph is not guaranteed to return identical approximate rankings; only the physical index of the original run reproduced 96/96 (Phase 3). nDCG@10 BM25 0.7491 / vector 0.7359 / hybrid 0.7727 in all runs. I did not tune anything, and `heldout-final` is untouched.

## 9. Measured overhead of verification

`scripts/measure-verification.sh` (dedicated `*_test` database + disposable index; 600 SYNTHETIC tenant documents, 3 principals, real model; Apple M3 Pro, 12 CPUs, 19.3 GB; PostgreSQL 16.16 and OpenSearch 2.19.9 single node, 1 shard, 0 replicas, refresh 1 s, loopback, security disabled; in-process, no HTTP/TLS; depth 100, `limit 10, unit=document`; 120 requests per mode, 2026-12-23). Artifact: `ops/measurements/verification-20261223T061415Z.json` (timings, counts and configuration only):

| Mode | candidate collection p50 / p95 | verification step p50 / p95 | verified path total p50 / p95 |
|---|---|---|---|
| bm25 | 20.9 / 25.2 ms | 18.0 / 21.2 ms | 50.0 / 58.1 ms |
| vector | 18.9 / 21.4 ms | 14.8 / 16.0 ms | 42.7 / 46.5 ms |
| hybrid | 38.0 / 48.6 ms | 16.5 / 18.2 ms | 64.0 / 69.4 ms |

8 concurrent clients, hybrid: 240 requests, p50 126 ms, p95 148 ms, 62.8 requests/s, no errors. The verification step is one fresh PostgreSQL connection, the snapshot and one batched read of up to 200 candidates (hybrid unions two arms); **no pooling was built**, so connection setup is paid per request and is included in the figure. Suppression was 0 per request in this workload (the index was consistent), so this is the no-denial cost. These are local operating observations on one machine, not an SLO and not a statement about other data sizes or hardware.

## 10. Known limitations and residual risks (for Codex to judge)

1. **Verification window**: a revocation committing after the snapshot but before delivery is not enforced for that response; source-side changes are unknown until synced and projected. Not closed; documented and tested.
2. **Shared index** (see section 8): isolation relies on filters + verification + DB constraints, not on separate indices; BM25 statistics are shared (benchmark protocol changed as described), and a wrong filter has a larger blast radius than a separate alias would. The per-hit scope check and verification bound it; a separate alias per scope is the natural hardening and was not built.
3. **No indistinguishability claim**: raw ranking scores (`score`, `lexical_score`) depend on shard-wide statistics that include hidden documents, and timing can differ (a denied candidate costs the same verification work but was a candidate); only shape and metadata are tested identical. Candidates that are stale/tampered can occupy pool slots (reported generically as `results_bounded`).
4. **Tampering detection is for claimed identity fields** (id, source id, corpus, version, hash, scope), not for the *vector* contents: a tampered embedding could change ranking, not authorization or served text.
5. **Demo identity**: no IdP, rotation, MFA, device binding or per-client throttling (only the global concurrency gate); 256-bit tokens make guessing infeasible but nothing limits attempts. Malformed tokens skip the database, so they are slightly faster than unknown well-formed ones.
6. **One connection per verification**, no pool; a database outage fails every request closed (by design), and a request with zero candidates opens a snapshot but reads no records.
7. **Unit tests use a labelled fake authority** (policy reused, SQL not); every database/snapshot property is covered only by the real-PostgreSQL tests. Most engine tests use the deterministic fixture embedder (labelled, `tests/` only); the real model is exercised in 3 integration tests, the live smoke and the measurement.
8. **Estimated tokens** are a heuristic; no LLM-token accuracy is claimed. `has_more` is relative to a bounded candidate pool (`results_bounded`).
9. **No FK from `records` to `tenants`**; tenants/principals are synthetic by constraint, so nothing here is evidence about real tenants.
10. Scheduler/daemon, CI execution, HA, hosted deployment, load and failure behaviour of a multi-node cluster are still not present or measured. The public source rights metadata is unchanged; no issue text is published.

## 11. Commands and results (2026-12-23, pinned local stack)

| Command | Result |
|---|---|
| `uv lock --check` | passes (59 packages; no new dependency) |
| `uv run ruff check src tests` / `ruff format --check src tests` | pass / 98 files formatted |
| `uv run mypy` (strict) | no issues, 53 source files |
| `uv run pytest` | **479 passed** (Phase 3: 379) |
| `scripts/test-integration.sh` | **267 passed** (Phase 3: 170); real PostgreSQL + OpenSearch + real model |
| `docker compose config -q` | valid |
| `contextforge db migrate` (dev) | applied 0005; 1,306 records unchanged; `reconcile --no-repair` clean; `eval identity` = supplement |
| `contextforge sandbox seed && worker drain` (dev) | 12 inserted, 12 projected with the real model, 0 dead letters |
| `scripts/measure-verification.sh` | section 9 |
| `scripts/eval_isolated.py` | section 8 |

## 12. Hand-off for Codex

1. Re-run `scripts/dev-up.sh && scripts/test-integration.sh`; `uv run pytest`; read `src/contextforge/retrieval/verify.py` and `online.py` first (the whole security argument is there), then `access/policy.py`, migration `0005`, `api/views.py`.
2. Reproduce: `contextforge db migrate`, `contextforge sandbox seed`, `contextforge worker drain`, issue tokens with `--token-file`, run the curl examples in the README, apply `sandbox scenario` pairs, and `contextforge sandbox matrix`. Adversarial checks worth repeating: tamper an indexed document with `curl -XPOST …/_update/<id>` and confirm it is never served; hold `LOCK TABLE records IN ACCESS EXCLUSIVE MODE` in `psql` and confirm 503 within the deadline.
3. Decisions for the owner: whether to commit Phase 4; whether to accept the shared index or build a separate alias per scope before Phase 5; whether the 90/96 and 94/96 ranking notes are acceptable (all aggregates equal) or the benchmark should be re-frozen against an isolated profile.
4. State left behind: stack running, 12 synthetic documents seeded and projected in the dev index (opt-in, re-creatable), no API process, no live sessions, no token files.

## 13. Review remediation addendum (Codex `PHASE_04_REVIEW.md`, 2026-12-23)

Codex independently re-ran the original 746 tests (all passed) and reproduced **seven further failing cases** with probes the original suite did not cover. All four findings were real. The seven cases were run **unchanged** (`tests/unit/test_phase4_review_edges.py`: 4 tests, `tests/integration/test_phase4_review_cap.py`: 3 tests) and the final run passes all seven; I did not weaken any assertion. Nothing was committed.

### Finding 1: hidden-candidate cap leaked through `results_bounded` / `incomplete` (I8) - fixed

*Cause:* `pool_bounded` was computed from the **unverified** arm lengths, so nine stale denied candidates in a full window flipped the flag (`True, True` before projection, `False, False` after) while the visible result was identical.
*Fix:* `bounded` is now computed in `_rank` from the **verified, per-arm lists only**: it is true iff verified candidates alone fill an arm's candidate window. It is therefore never a function of how many hidden, stale, deleted or denied candidates were offered. `has_more` was already verified-only and is unchanged. The field names and the `search/2` / `context/1` contracts are kept; only the semantics are narrowed and documented (README, API section).
*Honest limit (documented):* `false` is **not** a completeness promise. The window is bounded in every response and hidden candidates can occupy window slots, pushing relevant verified documents out of it; this is a recall/ranking effect, not claimed away. A constant `true` was rejected because it would make `incomplete` meaningless.
*Evidence:* Codex's three cases (3 modes × search and context) now pass. New real-store tests (`tests/integration/test_phase4_fix_regressions.py`): stale ACL and deleted compositions × 3 modes before and after projection, near-cap (10 verified vs 9 verified + 1 stale offer), zero visible (all hidden, before and after projection), and the **public** scope with 9 tombstoned-but-still-indexed pages; unit tests add stale-version and hash-mismatch candidates, an empty index and a full window of hidden candidates. Metadata tuples `(results_bounded, incomplete, has_more, count, evidence)` are compared across with/without hidden documents.

### Finding 2: hybrid union overwrote per-arm claims before verification (I2) - fixed

*Cause:* candidates were de-duplicated by record ID into one dict (last arm wins) before verification, and `_rank` accepted every occurrence of an ID once the winning claim passed.
*Fix:* **every occurrence (one per arm) is verified.** The gate still reads the unique IDs in one batched query in one snapshot (the 1,000-occurrence total bound is unchanged and now applies to occurrences: 2 × depth ≤ 1,000), returns the authorized records (`Snapshot.records`), and each occurrence is compared with `record_matches_candidate` (`Snapshot.claim_ok`: version, content hash, source ID, corpus). A stale arm contributes no rank, no score and no RRF term; a valid claim in the other arm is neither suppressed nor discounted. Document collapse and rendering use the authority row.
*Evidence:* Codex's two directions pass. Added: version **and hash** mismatch × either arm (RRF equals exactly the surviving arm's `1/(60+rank)`), both arms stale → absent, both consistent → both counted, the verifier is shown both occurrences; on the real engine, an **actual index refresh between the arms** (vector arm sees version 1, lexical sees version 2 after a worker projection → only the lexical arm scores and the served text is the new authority text), tampered version/hash in either arm through a proxy over the real backend, both arms stale, and the 1,000/1,001 occurrence bound on a real gate.

### Finding 3: the Context budget ignored variable-length emitted fields - fixed

*Cause:* only title, label, URL and snippet were counted plus a fixed 40-token allowance, so e.g. a 2,200-token attribution returned under a 111/200 budget.
*Fix:* the budget now charges **the estimate of each evidence item's full serialized JSON** under the existing conservative estimator: every key, punctuation mark, number, timestamp and every variable string (title, text, label, URL, source/document IDs, path, anchor, source version, rights status, attribution), with no deduplication credit for values emitted twice. The item's own `estimated_tokens` is charged at its 5-digit worst case so the stated cost is never below the estimate of the JSON actually returned. If the mandatory part (everything but the snippet) plus a minimal snippet does not fit, the **whole item is skipped** (citation identity is never truncated) and counted in `items_omitted_for_budget`; the snippet cap shrinks geometrically until the item fits; the byte cap still drops trailing items and refunds their tokens. The per-item constant `freshness.semantics` string moved to one response-level `freshness_semantics`, and `budget.counts` states what is counted. Still an estimator, not an LLM tokenizer.
*Consequence worth knowing:* charging the JSON structure makes one item cost roughly 400-600 estimated tokens (live: 613 and 600), so budgets under that return no evidence; the default budget was raised from 1,500 to 2,000 (limits unchanged, 64-8,000). Tests using small budgets were adjusted for this; no safety assertion was relaxed.
*Evidence:* Codex's case passes. Added: oversized attribution, title or source version skips the whole item (3 params); long path/anchor/document ID/rights status are floor-counted and a budget below the floor returns no evidence; `estimate(item JSON) ≤ item.estimated_tokens` and `Σ cost == used ≤ limit` for every response; truncation never alters source ID/URL/title/attribution; Unicode provenance at three budgets; accounting after byte-cap drops; Hypothesis planner properties rewritten for the new cost function.

### Finding 4: unexpected exception text reached structured logs - fixed

*Cause:* the formatter serialized `str(exc)` (redacting only URL credentials and GitHub-style tokens), and `uvicorn`/`opensearch`/`httpx` loggers were unconfigured.
*Fix:* (a) **exception messages and tracebacks are never logged**; a record carries the class name, a SQLSTATE or short `code` when present, and a message only for classes that declare `log_safe = True` (the `BackendError` family, `AuthorityUnavailable`, `Unauthenticated`: fixed, reviewed strings), and even that passes through redaction and a 200-character cap. (b) Redaction now recognises `cfs_…` demo-token shapes and `Bearer …` values. (c) Third-party loggers (`uvicorn`, `uvicorn.error`, `opensearch`, `urllib3`, `httpx`, `httpcore`, `psycopg`) use the same formatter at WARNING and above (their DEBUG output carries request bodies) and `uvicorn.access` is disabled (it prints query strings; `serve` already set `access_log=False`). (d) Validation errors echo only the names of **our own** parameters; an unknown field name is reported as `<unknown>` (it is attacker-chosen text), so a forged body field is no longer reflected or logged. Diagnosability is kept: `exc_type`, SQLSTATE/code and the server-generated request ID.
*Evidence:* Codex's case passes. Added: canary query text + fabricated demo token + connection string in an exception on **every** online route (public/sandbox × search/context): generic 500, nothing in the body or the log; psycopg `OperationalError` carrying a canary/token/password from a failing authority → generic 503 on three routes; the same on a **real** PostgreSQL gate (hook-injected) for search and context; a `RuntimeError` inside verification; `BackendError` text redacted; formatter unit tests (arbitrary text dropped, safe messages redacted, SQLSTATE/code kept, malformed code dropped, token/bearer shapes, third-party records and disabled access log); unknown-field reflection.

### Mutation checks of the fixes

Each fix was mutated and the tests must fail: old by-ID claim check → 6 unit + 5 real-stack failures; unverified pool length → 5 unit + 15 real-stack failures; budget ignoring attribution → 4; formatter logging all exception text → 7. All files restored (diff-verified) and the suites re-passed.

### Verification (2026-12-23, pinned local stack)

| Check | Result |
|---|---|
| `ruff check src tests` / `ruff format --check` | pass / 101 files formatted |
| `mypy` (strict) | no issues, 53 source files |
| `uv lock --check` | passes (59 packages; no new dependency) |
| `uv run pytest` | **514 passed** (original 479, +35) |
| `scripts/test-integration.sh` | **291 passed** (original 267, +24); real PostgreSQL 16.16 + OpenSearch 2.19.9 + real model |
| Codex's seven cases, unchanged | **7/7 pass** (4 unit + 3 integration) |
| `contextforge reconcile --no-repair` (dev) | scanned 1,318, ok 1,318, no findings |
| `contextforge eval identity` | authority `8576c97d…e6e964`, index `5f3c4ca0…dc1ec`, 1,205 eligible: equals the supplement |
| Frozen files | `FROZEN.json`/`qrels`/`queries`/supplement unchanged (`e024f080…`, `a17a0804…`, `742fd8e4…`, `3aa545ab…`) |
| Isolated held-out re-run (`heldout-phase4-fix-isolated`) | aggregates equal; identical to the earlier isolated run on 96/96 rankings and to `heldout-final` on 94/96 (the same `q066` vector/hybrid approximate-HNSW pair) |
| Live smoke (dev stack, loopback, tokens in 0600 files, then deleted) | public hybrid search and sandbox search as bob/alice behave as before; `context` 1,213 of 1,500 used, every item's full-JSON estimate ≤ its stated cost, 1 verified item omitted for budget, `incomplete: true`; no token → 401; a forged body field → `invalid parameter(s): <unknown>`; the server log contained no `cfs_` token and no query text (0 matches in 12 lines); API stopped, port closed, sessions revoked |

805 tests pass in total (514 unit + 291 integration). No prior measurement or artifact was modified (the verification-overhead artifact predates the fixes; the added per-occurrence verification does not change the batched read, and I did not re-measure it).

### Remaining limitations after remediation

* All items in section 10 stand. Additionally: `results_bounded=false` does not mean exhaustive; a window shared with stale or hidden candidates can lose relevant verified documents; ranking/timing indistinguishability is still not claimed.
* The 400-600-token cost of one evidence item (a consequence of charging full JSON with a conservative estimator) means the estimator over-counts relative to real LLM tokenizers; it is a bound, not a measurement.
* Third-party libraries may still print to stderr outside the logging framework (a raw `print`, or a crash before logging is configured); only the logging path was hardened and tested.
* **Shared index (Codex decision, adopted):** the shared physical index is accepted only for local, entirely synthetic sandbox experimentation, never as a tenancy guarantee, and a filtered alias does not give physical isolation (shared shard statistics still influence scores). The frozen benchmark and original results stay immutable; the isolated public-only mirror is the reporting protocol, with approximate-HNSW variation recorded (`q066`); shared-run artifacts remain diagnostic. Before any externally reachable demo the public-serving physical index must contain only approved public material, with the sandbox in an isolated local/deployment profile, and index separation plus worker/reconciliation/generation routing must be evaluated: **tracked as a Phase 6/7 acceptance criterion**. No real confidential tenant is permitted. A multi-index architecture was deliberately not built as a workaround for finding 1; it would not remove stale denied candidates inside a tenant.
* Deployment still needs separate rights, identity, network, quota, concurrency and availability review.

### State left behind

Dev stack running (PostgreSQL, OpenSearch), 1,318 records (1,306 public + 12 synthetic) all projected, outbox empty, no API/worker process, no live sessions or token files, no `cf-*` indices. All changes remain uncommitted; the last local commit is `7075074`. I stopped before Phase 5.

## 14. Codex independent closure

See `PHASE_04_CLOSURE.md` for the independent review and exact execution scope: original remediation 514 unit + 291 integration tests passed, two additional narrowly scoped review hardenings (third-party free-form log suppression and worst-case serialized boolean token estimate) with final 516 unit tests and 24 targeted real integration tests passing. The local gate is accepted for Phase 5. Existing performance measurements predate these changes.
