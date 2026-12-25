# Implementation phases

> **Status (2026-12-25): complete.** All eight phases are implemented and reviewed, the source is public under the MIT licence and the browser-only demo is published. This file is the original development plan, kept as a historical record. The process notes in it (who implemented and who verified, model preferences, per-phase prompts and review files) describe how the work was done, not how to contribute. The `PHASE_0N_PROMPT.md` and `*_FIX_PROMPT.md` files it mentions were internal hand-off documents and are not part of the public repository. Current state: [README](../README.md), [PUBLIC_RELEASE.md](PUBLIC_RELEASE.md) and [PHASE_08_RELEASE.md](PHASE_08_RELEASE.md).

Claude Code implements one phase at a time, with Codex verifying the actual changes and test outcomes. Prefer model alias Sonnet with high effort for implementation if the subscription offers it; reserve a stronger available Claude model for difficult design/debugging reviews when appropriate. Do not silently switch to usage-billed API authentication.

| Phase | Deliverable | Exit evidence |
|---|---|---|
| 1 | Local-first foundation, versioned normalized records, one public connector, lexical baseline | Unit suite, connector fixtures, reproducible OpenSearch integration setup, BM25 query through API when Docker is available |
| 2 | Semantic and hybrid retrieval, application-level rank fusion, evaluation harness | Same-corpus dev/held-out ranking setup, model and query settings, test results |
| 3 | Incremental indexing and consistency | Version ordering, tombstones, retry/idempotency, freshness timestamps, event replay tests |
| 4 | Enterprise sandbox, access checks and Context API | Positive/negative ACL and tenant tests, stale/revoked/deleted cases, verified structured evidence |
| 5 | Search UI and diagnostics | Real public-corpus search UI, inspectable ranked results, isolated sandbox, source status |
| 6 | Evaluation, distributed and load experiments | Held-out corpus results, latency/throughput/recovery with actual topology and measured evidence |
| 7 | Free deployment and portfolio package | Validated public URL if available, real data sync, offline showcase, reproducible instructions and demo |

## Phase 1 kickoff and acceptance criteria

The architecture review is complete. Read ARCHITECTURE_DECISIONS.md and INVARIANTS.md, which supersede earlier conflicting details. Use a single real source type for Phase 1 and implement the versioned schema now.

Start by inspecting this repository and available Python/Docker runtimes. This is a new repo. Do not modify global software.

Implement a compact backend foundation:
- Python 3.11 dependency manifest/lock, package structure, FastAPI application, typed config/schemas, health endpoint, basic typed search response and source metadata.
- Local Docker Compose for PostgreSQL and OpenSearch, explicit index mappings, secrets via local env, health checks and minimal safe default networking. Provide a one-command documented local start; avoid adding paid services.
- A canonical document record with deterministic source ID, source type, source URL, title, content, source updated timestamp (nullable), indexed timestamp, source version, monotonic version_seq, deletion/tombstone state, corpus_id, visibility, license and access metadata; versioned strict mapping. Do not imply that phase 1 includes completed permission enforcement. Keep public route scoped to public records.
- One bounded opt-in GitHub public-issues connector, with fixed allowlisted public repositories and fixture-based tests; defer documentation as a second source until after the first vertical slice. Handle pagination, rate limits, timeouts and missing fields; filter PRs out of issue records unless intentionally supported. Include reproducible fixture tests. Provide a CLI command for a small initial real corpus from allowlisted public repos, honoring source policies. No fabricated results.
- Index adapter and lexical/BM25 query using the actual OpenSearch index. Return snippet, score, source URL, update/index timestamps, and source filters. Provide an in-memory fake only for isolated unit tests; never silently substitute it in a public demo.
- Unit tests for normalization, config and API behavior; OpenSearch integration tests called out separately. If Docker is not accessible, add tests but report them as unrun and provide exact commands for later execution.
- Update README with setup, source provenance, configuration, real ingest & search commands, test commands and limitations. Add `.gitignore`, `.env.example` with placeholders only, and a small initial CI workflow if possible.

Do not implement later phases in this first pass. Run all available tests and static checks; report command outputs rather than invented results. Before handoff, inspect changed files for unsafe secrets and correct source/tenant scoping.

## Phase 1 additional review gates

Use app-level external version indexing safely, test deterministic IDs, duplicate/older index writes, mapping drift, reserved public-corpus scope, and the first real BM25 ordering test. Pin images and dependencies with a lockfile. Bind local datastore ports to loopback, document security mode, and cap/sanitize untrusted content. Keep user-facing implementation scope small. If full Docker or real ingest cannot be run, document precisely which tests remain pending and why; do not advance the integration gate until they are exercised. See ARCHITECTURE_DECISIONS.md and INVARIANTS.md.

## Phase 2 kickoff and acceptance criteria

Phase 1 local gate accepted in `PHASE_01_CLOSURE.md` (260 independently passing tests against unit and actual integration suites). The concrete Phase 2 implementation requirements are in `PHASE_02_PROMPT.md`. Expand the genuine, license-reviewed technical-documentation corpus; add actual local embeddings and OpenSearch vector retrieval plus transparent application RRF; retain the original BM25 baseline and evaluate all retrieval arms on comparable frozen data with measured relevance, latency, coverage and uncertainty. Preserve existing PostgreSQL records and version/isolation invariants; verify new index generation migration/rollback. No later-phase authentication, outbox, UI, distributed experiment or deployment yet.

## Phase 3 kickoff and acceptance criteria

See `PHASE_02_CLOSURE.md` for independently reproduced Phase 2 evidence and a required benchmark freeze hardening step before source/index changes. Implement `PHASE_03_PROMPT.md`: transactional PostgreSQL outbox, leased/fenced worker, version-guarded embeddings and external-version projection, explicit tombstones and bounded source/index reconciliation. Exercise crash, retry, replay, concurrent worker, stale deletion and generation-race regressions against actual isolated services. Record freshness/backlog and recovery evidence; preserve frozen benchmark and genuine corpus. Phase 4 verified authorization remains separate.

## Phase 4 kickoff and acceptance criteria

See `PHASE_03_CLOSURE.md` and `PHASE_04_PROMPT.md`. Implement server-resolved demo principals, tenant/group/document ACLs, clearly separated synthetic enterprise sandbox, pre-filtered retrieval and a fresh consistent batched PostgreSQL verification snapshot for every online retrieval/fallback/context path. Return only authoritative current permitted evidence, no suppressed metadata; fail closed when authority unavailable. Add a typed token-budgeted Context API, race/negative/positive invariant test matrix and actual-service evidence. Preserve genuine corpus and frozen benchmark. Phase 5 UI and public deployment remain separate.

## Phase 4 follow-up gate (2026-12-23)

The original Phase 4 suite independently passed (746 tests), but `PHASE_04_REVIEW.md` records seven newly failing regression cases. Complete `PHASE_04_FIX_PROMPT.md` and repeat the independent gate before Phase 5. Preserve the frozen held-out protocol; use the isolated public-only evaluation mirror and report approximate ranking variation. The shared physical index is confined to local synthetic sandbox experimentation. Before Phase 7 external exposure, validate a public-only physical serving index with approved content, separate from the synthetic sandbox profile (and test routing, worker/reconciliation, readiness and index generation invariants if deploying both profiles). A filtered alias alone is not physical separation. No real private data or production tenancy guarantee.

## Phase 5 kickoff and acceptance criteria

The local Phase 4 gate is accepted in `PHASE_04_CLOSURE.md` after independent full and targeted real-datastore verification and two narrow Codex hardenings. Follow `PHASE_05_PROMPT.md`: responsive original Next.js/TypeScript search workspace, real public search and source status, inspectable ranking/verification provenance, Context API explorer, local opt-in synthetic sandbox, bounded same-origin API connection, safe rendering and no credential exposure, reproducible local startup and frontend/backend test evidence. Public deployment, distributed tests and actual physical separation of public/sandbox deployment profiles remain later gates. Keep this phase local and uncommitted for independent review.

## Phase 6 kickoff and acceptance criteria

The local Phase 5 gate is accepted in `PHASE_05_CLOSURE.md` (206 frontend tests and Claude's 164 real-browser checks; prior independent backend suite 516 + 291). Follow `PHASE_06_PROMPT.md`: repeatable, physically isolated documentation-only public candidate authority/index; preserved frozen relevance protocol; real verified-API latency, goodput and concurrency experiments; memory-bounded three-node search cluster, measured node loss and recovery, identity verification and reproducible content-free evidence. Never operate fault/mutation experiments on the dev stack. No deployment or external exposure. Record actual outcomes and limitations, stop for review.

## Phase 7 kickoff and acceptance criteria

See `PHASE_06_CLOSURE.md` and `PHASE_07_PROMPT.md`. Prepare a genuine interactive browser search snapshot candidate with reproducible static export, approved-source provenance, modern UI, actual browser verification, and a clear snapshot/live distinction; assess a no-cost hosted verified API separately. Preserve local functionality, source rights boundaries and original evidence. Prepare the publication packet and portfolio case study. External launch requires owner approval and actual outside-network URL verification; no public availability is claimed from preparation alone.

**Phase 7 status:** implemented, independently reviewed and published on 2026-12-23 (see `PUBLIC_RELEASE.md`). **Phase 8** (product presentation, screenshots and the product video) was published on 2026-12-25 and is recorded in `PHASE_08_RELEASE.md`.
