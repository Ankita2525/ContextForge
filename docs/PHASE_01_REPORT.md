# Phase 1 report

Date: 2026-12-22 (supersedes the 2026-12-21 first-pass report; its Docker-unavailable results are replaced by the runs below). Scope: Phase 1 only (docs/IMPLEMENTATION_PLAN.md) plus the corrections required by `docs/PHASE_01_REVIEW.md`. All work is **uncommitted** for Codex's follow-up review. Nothing was pushed, deployed or written to any external service; no GitHub token was used, configured or requested; no paid service or new account.

## Verdict

All four required corrections are implemented with regression tests. The complete local gate was actually exercised this time: the pinned Compose stack (PostgreSQL 16.16, OpenSearch 2.19.9) was started with `scripts/dev-up.sh`, **all 52 integration tests pass** against it (208 unit tests, lint, format, mypy and the lock check also pass), and a bounded unauthenticated live ingest of public `fastapi/fastapi` issues was projected into the real index and searched through the CLI and the HTTP API with real BM25 scores and source links.

What this does **not** establish: the GitHub Actions workflow has never run (it needs a push, which was not authorized); the results are one machine, one run, with a ~100-issue smoke corpus (not a relevance benchmark); and closing the gate is Codex's/the owner's call after independent re-verification. Phase 2 was not started.

The first contact with the real services found three defects that no unit test could see; they are fixed (see "Defects found only by the real stack").

## Environment

| Item | Observed |
|---|---|
| Python / uv | `/opt/homebrew/bin/python3.11` 3.11.15; uv 0.12.7; `uv lock --check` passes (46 packages) |
| Docker | Docker Desktop daemon running; server 29.8.2, 12 CPUs, 8.3 GB visible to Docker; context `desktop-linux` (not changed) |
| Images (pulled by digest from `compose.yaml`) | `postgres:16.16-alpine@sha256:e7642ac3…c93`, `opensearchproject/opensearch:2.19.9@sha256:a18d1ba5…b43`; OpenSearch reports version 2.19.9 |
| Bindings | `127.0.0.1:15432` (PostgreSQL) and `127.0.0.1:9200` (OpenSearch) only; 9600 not published; confirmed with `lsof` |
| Existing containers | An unrelated project's exited containers and the owner's PostgreSQL on :5432 were not touched. Only Compose project `contextforge` was started. |
| State left behind | The two project containers and their named volumes are **still running** for review. Stop with `docker compose down` (add `-v` to delete the data). A temporary API process was started and stopped (port 8000 confirmed closed). |

## The four corrections

### 1. Checkpoint contract (blocking)

`run_issues_sync` no longer derives a checkpoint from a failed or rate-limited incremental run. Two separate pieces of state now exist:

- `since` = completed-listing watermark. It advances only when a listing was read to its end without error.
- `resume.after` = bounded-continuation cursor, written only when a run stopped *cleanly* at its own page/issue cap. The next run starts there inclusively (equal-timestamp records are re-fetched and deduplicated, never skipped) while `since` stays frozen. At an issue cap the cursor is the timestamp of the first *refused* issue, so a cap that lands between equal-timestamp siblings still converges.
- A failed/rate-limited run, even after fetched pages, returns `next_checkpoint = None`; `ingest.py` then persists the prior committed checkpoint unchanged (records it did fetch are applied; replay is idempotent).
- A continuation that cannot advance (more records share one timestamp than the caps allow) fails with an explicit error and keeps the checkpoint, instead of repeating forever. Raising the cap resolves it with no state surgery (tested).
- Invalid stored checkpoint/cursor values fail before any listing request.
- The newest-window bootstrap is explicitly labelled (`bootstrap.scope = "newest_window"`, `stopped_by`, `history_complete`, `oldest_updated_at`), carried forward by later runs, exposed by `/v1/public/sources`, and a test proves an older record outside the window is neither tombstoned nor changed.

The old test `test_mid_run_failure_keeps_progress_only_for_fetched_prefix_in_incremental` that asserted the advancement was replaced by tests asserting the opposite (5xx, rate limit, resumed scan, bootstrap). Mutation check: making failed runs advance the checkpoint again makes 3 unit tests fail.

Limitation stated honestly: continuation relies on GitHub honouring `sort=updated&direction=asc` (it is not re-sorted), and after a *page-limit* stop the cursor is the last handled item because the next page's first item is unknown.

### 2. Corpus-scoped identity and explicit access metadata (blocking)

- Identity is `(corpus_id, source_id)`: `UNIQUE (corpus_id, source_id)`, `record_id = UUIDv5(corpus, source_id)`, and every store read/lock/upsert/tombstone/`all_for_source`/sync-state path takes `corpus_id` as an explicit argument (no default). The same `source_id` in two corpora is two independent records; a conflict, tombstone or newer version in one never touches the other (tested in PostgreSQL and, for documents, in real OpenSearch).
- Compatibility choice (documented in `make_record_id`): the `public` corpus keeps its v1 derivation so already-stored IDs and projections stay valid; other corpora hash `corpus:<corpus_id>:<source_id>`. The name spaces cannot overlap (`source_id` must start with `<source_type>:`; corpus IDs match `^[a-z0-9][a-z0-9_-]{0,62}$`, no `:`), and the database enforces the real invariant independently.
- `acl_principals` (canonical sorted/deduplicated `user:`/`group:` principals, ≤ 64) is in the model, hash (only when non-empty), PostgreSQL (CHECK: public records have none), and the strict v2 mapping. Phase 1 stores and validates it only: **nothing evaluates it, no authentication exists, and no restricted record is ingested.**
- Migration `0002_corpus_scope_acl` is additive; `0001` is unmodified (its checksum is still verified). An integration test applies it on top of a populated v1 database and proves `record_id`, `content_hash`, history and the sync checkpoint are unchanged and a re-applied record is a DUPLICATE, not a conflict. Its `down` is destructive for the ACL column and fails atomically if two corpora already exist (tested). Projection markers are reset so existing rows re-project into the v2 index.
- Index schema bumped to **v2** (`acl_principals`, `repository_license_*`). No v1 index was ever created anywhere, so nothing needed migrating; an old `-v1` index would be reported as drift.
- Isolation proofs: public queries return the public record only and the restricted twin is not even counted in `total`; restricted/other-corpus/tombstoned/ACL-bearing documents are refused by the model, the DB CHECKs, the query filter and the response check.

### 3. Index conflict handling and defensive scope

- `_resolve_conflicts` now classifies a 409 strictly: DUPLICATE needs the exact `version_seq` **and** hash; STALE needs a newer *verified* sequence; the engine's own external `_version` must equal the document's `version_seq`; anything else (missing/non-integer/boolean/zero sequence, `_version` disagreement, a lower stored sequence after a 409) is an `ERROR` with the safe detail `inconsistent_index_metadata`, stays pending and logs no document content. Missing hash with an equal sequence is a CONFLICT, never a duplicate. Mutation check: accepting a newer sequence with an equal hash as a duplicate makes a test fail. Verified against the real engine, including a deliberately tampered document.
- `search_public` now **fails closed**: any out-of-scope hit (wrong corpus, non-public, tombstoned, or carrying ACL principals) raises `ScopeViolation` → HTTP 503 generic body, so no partial page and no engine-reported total is returned. Neither the exception nor the log line contains the offending ID/title/corpus (asserted). A real-engine test deliberately removes the query filters and confirms the refusal. Malformed hits/responses are a safe `BackendError`. Stronger authority verification remains Phase 4.

### 4. Provenance wording

Source records, API and docs now distinguish repository metadata from rights in an issue: fields are `repository_license_spdx` / `repository_license_url` (DB columns renamed in 0002; no bare `license` anywhere), the attribution says the issue text is user-contributed and that the repository's MIT license is *not asserted to cover it*, and every search/sources response carries a `content_notice`. README states the same, that excerpts stay short with source links, and that no external publication is approved.

## Commands and actual results (2026-12-22)

| Command | Result |
|---|---|
| `uv lock --check` | passes (46 packages) |
| `ruff check src tests` / `ruff format --check src tests` | `All checks passed!` / `39 files already formatted` |
| `mypy` (strict, `src`) | `Success: no issues found in 19 source files` |
| `uv run pytest` (unit) | **208 passed**, 52 deselected, 1 warning (Starlette `TestClient`/`httpx` deprecation), ~1 s |
| `scripts/dev-up.sh` | exit 0 in ~35 s: images pulled by digest, both services healthy, migrations `[1, 2]` applied, index `contextforge-records-v2` created, mapping ok |
| `scripts/test-integration.sh` | **52 passed** in ~5.5 s (21 `test_store_pg`, 13 `test_ingest_pg`, 18 `test_opensearch`). First run: 15 failed/13 errors (see defects); final run exit 0. Concurrency tests repeated 5×, all passed. |
| `docker compose config -q` | valid |
| GitHub Actions workflow | **not run** |

Integration tests use the dedicated `contextforge_test` database (name must end `_test`; its schema is wiped) and disposable `cf-test-*` indices; afterwards no `cf-test-*` index remained and the development database was untouched.

## Defects found only by the real stack

1. **`/readyz` could never succeed against a real OpenSearch.** `health()` passed `params={"timeout": "2s"}`; opensearch-py treats `timeout` as the *client* request timeout and rejects `"2s"`, so every health call was reported "unreachable". Fixed (`request_timeout=2`); `/readyz` now reports `cluster green, index ok`. The stub-based unit tests could not catch this.
2. **`scripts/test-integration.sh` shell-sourced `.env`**, stripping the quotes from the JSON value `CONTEXTFORGE_GITHUB_REPOS=["fastapi/fastapi"]` and crashing settings parsing. It now reads only the keys it needs.
3. **First-insert race** under concurrent writers: `ON CONFLICT (corpus_id, source_id)` did not cover a simultaneous primary-key (`record_id`) collision, raising `UniqueViolation`. Now a bare `ON CONFLICT DO NOTHING`; the 8-writer test passed 5/5 repeats afterwards.

## Real data and actual search

Live, unauthenticated (no token configured; rate limit was 60/60 beforehand), default bounds, into the development database on the Compose PostgreSQL.

| Step | Command | Observed |
|---|---|---|
| Bootstrap | `uv run contextforge ingest github-issues --live` | `ok`, 21 requests, 20 pages, 2000 items seen, 1899 pull requests skipped, **101 issues inserted**, rate limit left 39 |
| Project | `uv run contextforge index sync` | 101 attempted, 101 indexed, 0 pending; `_cat/indices`: `contextforge-records-v2` 101 docs, green; alias → v2 |
| Replay | second `ingest` | incremental, 2 requests, 1 duplicate, rate limit left 37; checkpoint unchanged, `bootstrap` label preserved; `index sync` attempted 0 |

Corpus: **101 records** (1 open, 100 closed), updated 2026-01-12 → 2026-12-21, all repository license MIT, every URL matches `https://github.com/fastapi/fastapi/issues/N`, 0 non-public, 0 synthetic, 0 tombstoned, 0 conflicts, 3 redactions. Checkpoint `since = 2026-12-21T21:10:06Z`, `bootstrap = {scope: newest_window, stopped_by: page_limit, history_complete: false, oldest_updated_at: 2026-01-11T00:15:08Z}`. Three result URLs were fetched from github.com and returned HTTP 200.

**CLI** `uv run contextforge search "opentelemetry" --limit 5` → 3 hits from the real index, scores 6.76 / 6.18 / 5.87, e.g. `https://github.com/fastapi/fastapi/issues/16451`, with `<mark>` highlights, `source_updated_at`, `indexed_at`, `version_seq`, `repository_license_spdx`, attribution.

**HTTP API** (`uv run contextforge serve`, loopback; request carried a forged `X-Corpus-Id: tenant-a` header, which had no effect):

| `q` | total | top result (score) |
|---|---|---|
| `response_model streaming` | 7 | issues/16820 (title withheld; score (16.11)); next 9.86, 5.00 |
| `validation 422 NaN` | 29 | issues/16601 (title withheld; score (16.55)) |
| `startup shutdown events` | 8 | issues/617 (title withheld; score (28.76)) |
| `xss docs` | 45 | issues/16821 (title withheld; score (14.77)) |

Every response had `scope: public`, `retrieval: bm25_lexical`, `authority_verification: not_performed`, index `contextforge-records-v2` schema 2, per-result `source_url`, `source_updated_at`, `indexed_at`, `source_version`, `version_seq`, repository-license fields and the `content_notice`; `/v1/public/sources` showed `last_status ok`, the watermark and the bootstrap label. The server log contained query *length* only (no query text). The API process was stopped afterwards.

Observations, not claims of quality:

- **Lexical recall gap on code identifiers (observed).** PostgreSQL substring matching finds 4 records mentioning `opentelemetry`; BM25 returns 3. The fourth (#16823) only has `opentelemetry.sdk.trace` / `opentelemetry_sdk`, which the stock `english` analyzer keeps as single tokens. This is a real analyzer property and an input for Phase 2 ranking work; analysis was deliberately not changed here.
- About 100 issues is a **smoke corpus**, not a relevance benchmark. 95–98% of FastAPI's recently updated items are PRs, which the issues endpoint cannot exclude, so a 20-page bootstrap yields ~100 issues. Per the reviewer's direction the next corpus should add the planned licensed documentation connector (explicit source-specific licensing/attribution) plus public issues and a frozen labelled query set. No token is needed now.

## Security posture and limitations

- **No authentication, tenancy or access control.** `acl_principals` and `restricted` exist as inert, validated metadata. The public route is scoped by constants; nothing here is a claim of permission enforcement. Zero observed violations supports only the tested conditions.
- **Results are not verified against the authority** (Phase 4). The index can lag; responses say `authority_verification: "not_performed"`. Search does not depend on PostgreSQL, so it does not fail closed on authority loss yet.
- **OpenSearch runs with its security plugin disabled** (no TLS/auth) in `compose.yaml`: acceptable only because ports are loopback-bound. The optional basic-auth/CA client settings and secured clusters are untested. The development PostgreSQL password is generated into the git-ignored `.env` (mode 600); it appears in no tracked file (scanned). The throw-away test log in the scratch directory can contain it; it is not part of the repository.
- The API defaults to loopback and refuses other binds without an override; there is no per-client rate limiting, only a global concurrency cap.
- Source text is untrusted: sanitized, capped, e-mail/secret-shape redaction is best effort. **Consumers must still escape `title`.** A repository license does not cover user-contributed issue text; do not publish the corpus without a separate rights review.

## Known gaps

- Projection is a manual batch scan (`index sync`), not the Phase 3 outbox; no freshness objective; no deletion reconciliation (the connector has no delete path; the store supports tombstones).
- Version ordering relies on `updated_at` (1-second resolution); equal timestamps with different versions are conflicts. A repository rename/transfer needs an allowlist change (redirects are refused).
- A single machine and one run: no performance, relevance, HA or production-readiness claim is made.
- The integration PostgreSQL is now the pinned `postgres:16.16-alpine` image (previously a Homebrew 16.15 instance was used for the first pass).
- CI workflow (SHA-pinned actions) has never executed.

## Remaining work / for Codex's review

1. Independently re-run: `scripts/dev-up.sh && scripts/test-integration.sh`, then `uv run contextforge ingest github-issues --live && uv run contextforge index sync && uv run contextforge search "response_model streaming"` (the live step uses ~22 of 60 unauthenticated requests per hour).
2. Confirm the CI workflow on a branch only with the owner's approval to push.
3. Decide the Phase 2 corpus (licensed documentation connector + issues, frozen labelled queries) and whether to tune analysis for code identifiers.
4. Optionally `docker compose down` (add `-v` to remove data) when review is done.

No `CLAUDE.md` or existing specification/decision documents were edited; `.gitignore` additionally lists `.hypothesis/`.
