# ContextForge

Enterprise context and search infrastructure. The goal is to retrieve relevant, current, authorized evidence across multiple sources and expose it to people and AI applications.

**ContextForge is a locally verified search and context infrastructure system**, with a separately packaged [live public snapshot-search demo](https://ankita2525.github.io/contextforge-demo/). The deployed files and real browser searches were verified ([release report](docs/PUBLIC_RELEASE.md)).

- [Public demo](https://ankita2525.github.io/contextforge-demo/) — browser-side BM25F ranking over 1,198 genuine documentation sections. Fixed snapshot, not a hosted hybrid backend.
- [Technical case study](docs/CASE_STUDY.md) · [Architecture](docs/ARCHITECTURE_DECISIONS.md) · [Evaluation](eval/README.md) · [Final local validation](docs/PHASE_07_CLOSURE.md).

The full reproducible local implementation includes PostgreSQL authority, OpenSearch, local embeddings, verified retrieval, a Context API, sandbox and distributed fault experiments. Local tests passed: 722 Python unit, 381 integration, 354 frontend, 67 real-browser checks. This is not a production SLA. The public source snapshot omits local credentials, downloaded data, model weights, internal handoff prompts and private commit history.

## Two ways to use ContextForge

| | **Snapshot search** (static, Phase 7) | **Full local stack** (Phases 1-6) |
|---|---|---|
| What it is | a website that ranks every query in your browser over a fixed, versioned snapshot of FastAPI and OpenSearch documentation | PostgreSQL authority + OpenSearch + local embeddings + verified API + web workspace |
| Needs | a browser (to *build* it: this repo, Node 22) | Docker, Python 3.11, Node 22; no paid service |
| Ranking | keyword (BM25F), explainable per term | BM25, vector, hybrid (RRF) |
| Verified against a database at query time | **no** | yes (single REPEATABLE READ snapshot, fails closed) |
| Context API, sandbox, access control, distributed experiments | no | yes |
| Fresh? | as of the stated commits only | as of the last ingest |

```bash
# Snapshot search: build, review, hash and preview the static site locally
.venv/bin/python scripts/phase7_bundle.py                  # needs the dev database populated (scripts/dev-up.sh + ingest)
(cd web && npm run showcase:preview)                       # http://127.0.0.1:4173/contextforge/
```

The separate public demo repository is [contextforge-demo](https://github.com/Ankita2525/contextforge-demo). The approved snapshot and publication boundaries are documented in [docs/PUBLICATION_PACKET.md](docs/PUBLICATION_PACKET.md). Why a hosted live backend was not recommended: [docs/DEPLOYMENT_OPTIONS.md](docs/DEPLOYMENT_OPTIONS.md). How the snapshot would be refreshed: [docs/SNAPSHOT_REFRESH.md](docs/SNAPSHOT_REFRESH.md).

## Product scope

- **Public search:** real open-source documentation, release notes and issue records, with source links and synchronization timestamps.
- **Enterprise sandbox:** clearly labeled simulated organizations, users, groups, access changes and document versions, for reproducible authorization and freshness tests.
- **Developer context API:** ranked, verified evidence for AI applications.

## Read first

- [Project specification and acceptance criteria](docs/SPECIFICATION.md)
- [Architecture decisions and design trade-offs](docs/ARCHITECTURE_DECISIONS.md)
- [Verified retrieval invariants](docs/INVARIANTS.md)
- [Implementation guidance for Claude Code](CLAUDE.md)
- [Phases and verification gates](docs/IMPLEMENTATION_PLAN.md)
- [Phase 1 report](docs/PHASE_01_REPORT.md), [Phase 1 acceptance](docs/PHASE_01_CLOSURE.md)
- [Phase 2 report](docs/PHASE_02_REPORT.md), [Phase 2 acceptance](docs/PHASE_02_CLOSURE.md) and the [evaluation protocol](eval/README.md)
- [Phase 3 report](docs/PHASE_03_REPORT.md): outbox, worker, reconciliation, recovery runbook, measured freshness
- [Case study](docs/CASE_STUDY.md) · [Phase 6 report](docs/PHASE_06_REPORT.md) · [Phase 7 report](docs/PHASE_07_REPORT.md)

This repository is designed to run locally without paid services or model APIs. Public deployment is a separate validation task using free plans only. Any benchmark or security claim must be supported by a reproducible experiment.

## What Phase 1 contains

```
GitHub REST API ──► connector ──► PostgreSQL (authority) ──► projection ──► OpenSearch (derived)
 (allowlisted,       bounded,      versioned records,         `index sync`   strict mapping,
  public, no PRs)    checkpointed  tombstones, history,                      external versions,
                                   sync state                                BM25 (multi_match)
                                                                                  │
                                              FastAPI  /v1/public/search  ◄───────┘
```

- **Canonical record** (`src/contextforge/domain.py`): identity is **corpus-scoped**: `UNIQUE (corpus_id, source_id)` in PostgreSQL and a deterministic `record_id` = UUIDv5 of the corpus and natural `source_id` (the `public` corpus keeps its v1 derivation so existing IDs stay valid; every other corpus hashes `corpus:<corpus_id>:<source_id>`). Fields: `source_type`, `source_url`, `title`, bounded `content`, nullable `source_updated_at`, `source_version`, per-record monotonic `version_seq`, tombstone state, `corpus_id`, `visibility`, `access_model`, reserved `acl_principals` (canonical sorted `user:`/`group:` principals; **stored and validated only, never evaluated in Phase 1**, always empty for public records), `repository_license_spdx`/`repository_license_url`/`attribution`, `content_hash`, and `indexed_at`. Records are stored in PostgreSQL with a hash-only version history. Store reads, locks, upserts, tombstones and sync checkpoints are all keyed by corpus.
- **Version rules** (`src/contextforge/db/store.py`): same version + same hash is a duplicate; same version + different hash is a *conflict* (recorded, never applied); an older source timestamp is *stale* and ignored; a newer one becomes `version_seq + 1`. A tombstone is a version too, so a replayed old upsert cannot resurrect it.
- **Index** (`src/contextforge/search/`): strict (`dynamic: strict`) versioned mapping behind an alias, writes use OpenSearch *external versioning* with `version = version_seq`, mapping drift is detected and refused, and the public query always filters `corpus_id=public`, `visibility=public`, `tombstoned=false`, and a response containing any out-of-scope document is refused as a whole (503, nothing partial or counted) rather than filtered.
- **API**: `GET /healthz`, `GET /readyz`, `GET /v1/public/search`, `GET /v1/public/sources`.

### Not in Phase 1 (do not assume)

No authentication, tenants, groups or permission enforcement (the `restricted` visibility and ACL fields are modeled only; the public route cannot reach them). **Search results are not verified against the authority at request time** (invariants I2/I3/I6 arrive with Phase 4); every response says `"authority_verification": "not_performed"`. No outbox/worker, deletion reconciliation, vectors, hybrid ranking, UI, metrics endpoint or rate limiting per client.

## What Phase 2 adds

```
pinned git commit ──► doc connector ──► PostgreSQL ──► embed run ──► record_embeddings (derived cache)
(read-only git,       sections, IDs,    records        local ONNX         │
 license blob check)  provenance                       bge-small          ▼
                                            index rebuild: build v3 ─► validate vs PostgreSQL ─► alias swap
                                                                                                  │
 query ─► embed (local) ─► k-NN arm ─┐                                       OpenSearch v3 (knn_vector, lucene)
       └─► BM25 arm (unchanged) ─────┴─► RRF in the app ─► collapse to documents ─► response with per-arm ranks
```

- **Documentation connector** (`connectors/git_docs.py`, `connectors/doc_markdown.py`): pinned 40-hex commits from the code allowlist; blobless shallow `git fetch` (only with `--download`), no hooks/global config/shell, `core.symlinks=false`; only regular `100644` `.md` files under allowlisted paths; every blob re-hashed against its git object ID; the reviewed `LICENSE`/`NOTICE` blob SHA must equal the one at the pinned commit; hard bounds on files, bytes and output. Pages become bounded sections (≤1,800 chars) with deterministic IDs `doc_section:<repo>:<path>#<anchor>[~pN]`; a section's parent document (`doc:<repo>:<path>`) is the evaluation unit.
- **Versions:** `source_updated_at` is the **snapshot commit time** (documented in `extra.source_updated_at_semantics`), `source_version` is `git:<commit>:blob:<sha>:chunker<N>`. Blob SHAs are equality identifiers, never ordered: ordering comes from commit time, so an older snapshot cannot overwrite newer state (and re-applying one is refused). Records missing from a newer snapshot are *counted, never deleted* (reconciliation is later work).
- **Embeddings** (`retrieval/embeddings.py`): BAAI/bge-small-en-v1.5, MIT per its model card, 384-d, CLS pooling + L2 normalisation, passages `title\n\ncontent` (≤512 tokens), queries with the model's instruction prefix (≤128 tokens). ONNX (data-only protobuf, no remote code), CPU provider only, every file pinned to a revision **and** SHA-256 and re-verified on each load. Download is opt-in (`model fetch --download`). Vectors live in PostgreSQL (`record_embeddings`, derived, keyed by model key + input fingerprint + record version) and in the index; unchanged inputs are never re-embedded; NaN/inf/non-unit/wrong-dimension vectors are rejected.
- **Retrieval** (`retrieval/service.py`, `retrieval/fusion.py`): `bm25` (the unchanged Phase 1 query), `vector` (k-NN, scope filters applied *inside* the ANN search), `hybrid` (RRF `Σ 1/(k+rank)`, `k=60`, ranks 1-based, equal weights, ties by best rank then ID). All arms share one filter builder and one candidate depth (100). Totals are honest: `eq`/`gte` only for lexical, otherwise `candidates` (the number of candidates considered, not a global match count). A semantic mode never silently turns lexical: it is a 503 `semantic_unavailable`, or, with `allow_degraded=true`, lexical results explicitly labelled `degraded`.
- **Index generations** (`search/lifecycle.py`): `index rebuild` builds `<alias>-v3` *without* the alias, validates it record-by-record against PostgreSQL (IDs, `version_seq`, hash, tombstone, engine version, corpus/visibility/ACL, vector coverage) and publishes only if clean, via one atomic `_aliases` call. The old index is kept; `index rollback` swaps back and reconciles PostgreSQL's projection state.

## What Phase 3 adds

```
accepted change ──► PostgreSQL txn:  records + record_versions + index_outbox   (all-or-nothing)
                                                │
              claim (FOR UPDATE SKIP LOCKED, DB clock, fencing token)  ◄── worker(s)
                                                │  fresh authority read of the CURRENT version
              embed (outside any txn, guarded save) ─► write to OpenSearch (external version = version_seq)
                                                │  shared generation lock only for the write+ack
              ack (fenced, lease must be live) + bookkeeping, coalesce older events
                                                ▲
 reconcile: authority vs live index ── missing/stale → enqueue verified work; the rest → report / rebuild
```

- **Outbox** (`outbox.py`, migration `0004`): one row per `(record_id, version_seq, reason)`; identity and routing only (no text, vectors or credentials). Inserted by the same transaction as the record (`RecordStore.apply/tombstone`); duplicates, stale and conflicting inputs create no event. Pending/leased/done/superseded/dead states; leases use the database clock and a strictly increasing fencing token; an expired owner can neither ack nor retry nor change bookkeeping.
- **Worker** (`worker.py`): bounded batches, never trusts an event's payload (re-reads the authority and projects the *current* version, coalescing older events as `superseded` only after that write), exponential backoff with downward jitter, capped attempts → durable dead letter with a reason, explicit `requeue`. Embeddings are computed outside any transaction and saved with a version/hash-guarded write (a slow worker cannot replace a newer vector). An active record on a vector index is **never** indexed without its vector by the worker. Tombstones are versioned non-searchable documents (no content, no vector); the worker never issues engine deletes, so engine delete-version expiry cannot revive old content. A crash anywhere (including a real `SIGKILL` between the index write and the ack) recovers idempotently.
- **Generations:** alias swaps/rollbacks/rebuild-validate-publish take a PostgreSQL advisory lock *exclusively*; workers take it *shared* only for one write+ack. This is explicit serialisation with a resumable reconcile, **not** a cross-store atomic transaction. A same-version defect (hash/vector) is repaired by rebuilding into a new physical index generation (`-g2`), never by an external-version write the engine would refuse.
- **Reconciliation** (`reconcile.py`): bounded, resumable, idempotent comparison of every authority record with the live index. Missing/stale → verified events; hash/engine-version/vector/tombstone/scope defects → *requires rebuild* (reported); documents that are ahead of, or unknown to, the authority are quarantined in the report and never touched.
- **Source sync:** runs for one source are serialised by an advisory lock and saved by compare-and-swap on a checkpoint revision (a stale run cannot regress a watermark). GitHub listings replay from the previous watermark (`replay_from`) to cover page-shift skips; a listing never implies deletion. Pinned documentation can tombstone records absent from a *complete, strictly newer, verified* snapshot (`ingest git-docs --reconcile-deletions`), with a circuit breaker and no deletion of unreadable pages.
- **Evaluation gate** (`evaluation/corpus_identity.py`): `eval run` refuses to run on an inconsistent corpus (authority vs index vs embedding cache), on drift from the supplemental freeze, or if the corpus changes during the run; actual cluster topology is recorded.

### Operating the indexing worker

```bash
uv run contextforge worker run-once|drain      # one batch per thread / until nothing is due
uv run contextforge worker loop                # until SIGINT/SIGTERM; finishes the current record, hands back the rest
uv run contextforge worker status              # = ops status: queue, ages, retries, dead letters, lag, topology
uv run contextforge outbox requeue [--reason R]   # explicit retry of dead letters
uv run contextforge outbox prune --older-than-days 7   # finished events only; never pending/leased/dead
uv run contextforge reconcile [--no-repair] [--limit N --max-batches M --after CURSOR] [--verify]
uv run contextforge index rebuild --generation 2 --publish   # repair rebuild; then CONTEXTFORGE_INDEX_GENERATION=2
```

Recovery runbook (details and evidence in the Phase 3 report): **worker crashed** → nothing to do; leases expire (`CONTEXTFORGE_WORKER_LEASE_SECONDS`) and the next worker redoes the work idempotently. **Search engine down** → events retry with backoff and become dead letters after `WORKER_MAX_ATTEMPTS`; once it is back run `outbox requeue`. **Index suspected wrong / restored database** → `reconcile` (read-only with `--no-repair`), repair what it enqueues with a worker, and rebuild a new generation for anything it reports as *requires rebuild*. **Derived data is disposable:** the index and the embedding cache are rebuildable from PostgreSQL (`embed run` then `index rebuild`); back up PostgreSQL, not the index.

## What Phase 6 adds

- **Public candidate profile (local).** `CONTEXTFORGE_PROFILE=public` is a different, fail-closed mode: configuration refuses a database not named `*_public`, an alias not starting `cfpub-`, the development ports (15432/9200) and any GitHub credential; `contextforge profile init|build|verify` migrates and **locks** a dedicated database (a `profile_lock` row, a CHECK that admits only `public`/`doc_section`/public-visibility records from the two allowlisted pinned documentation sources, and triggers that forbid any tenant, principal, group, session or audit row); `profile build` copies the eligible documentation records **read-only from a dev database through the normal write path**, preserving record IDs, hashes, versions and provenance (no issue bodies, synthetic documents, ACLs, sessions or audit). The API refuses to start unless authority *and* serving index physically satisfy the profile, has **no sandbox routes at all** (not hidden: absent), lists no issue source, and `/readyz` reports only generic `public profile verified|check failing`. CLI commands that could admit other data are refused. Start it with `scripts/exp.sh init && scripts/exp.sh up single` and `scripts/public-profile.sh up`. This is a local candidate for rights review, **not** authorization to publish.
- **Multi-endpoint engine client and replicas.** `CONTEXTFORGE_OPENSEARCH_URLS` (several endpoints of one cluster, round-robin with bounded dead-node retry) and `CONTEXTFORGE_INDEX_SHARDS/REPLICAS` (applied when an index is created).
- **Load harness** (`contextforge.loadtest`, `scripts/phase6_measure.py`): closed-loop concurrency levels against the verified API, seeded genuine query mix, successes-only percentiles with failures accounted separately, requested vs achieved concurrency, content-free artifacts, SLO targets declared before the trials. It found and fixed a real defect: the admission slot was released after the response was written, so 16 clients on a limit of 16 saw ~7% 429s; it is now released when the handler finishes (regression test against a real uvicorn server).
- **Experiments** (`ops/profiles/phase6`, `scripts/exp.sh`, `scripts/phase6_fault.py`, `scripts/phase6_restore.py`): isolated compose project with guarded control (it refuses any container that is not an experiment container and any development port); results and the exact reproduction commands are in `ops/measurements/phase6/` and the report.

## What Phase 5 adds (`web/`)

A responsive Next.js 16 / React 19 / TypeScript app (Node 22, pinned lockfile, no third-party origins, no API keys). Every query goes through same-origin route handlers (`/api/cf/*`) with fixed upstream paths, validated and re-serialised parameters, body/response/time bounds, loopback-only `Host`/`Origin`, no caching and no logging; the API address is server-side configuration only. Pages: **Search** (modes with definitions, section/document granularity, repo/type/state filters, `has_more` pagination with no global count, honest empty/error/degraded/authority-failure states, a ranking inspector with per-arm ranks, raw scores, RRF terms from the server's `k`, identity, freshness and verification), **Context API** explorer (real `context/1` requests, estimated-token budget accounting, evidence cards, response JSON, placeholder-only curl), **Sources** (sync and readiness from the API), and **Sandbox** (only when `CONTEXTFORGE_WEB_SANDBOX=true` on a non-public profile): two independent demo-token sessions held in memory only, permission-filtered search and context evidence, and a before/after comparison driven by the operator CLI. Rendering is text-only (the API's `<mark>` is the sole markup, via an explicit tokeniser), links go only to `https://github.com`, synthetic `.invalid` URLs are labels, and every response is strictly schema-parsed. See [web/README.md](web/README.md) for the proxy security model, startup, tests and the live Chrome smoke test.

```bash
scripts/web-up.sh --sandbox     # Docker services + API :8000 + web :3000, loopback only
scripts/web-down.sh             # stops only what web-up started (--stack also stops Docker; volumes are kept)
cd web && npm run check && npm run smoke
```

## What Phase 4 adds

**Threat model in one paragraph.** Clients are untrusted: they can send any query, header, body field or bearer token. The trusted boundary is the local PostgreSQL authority, the API/worker processes and their loopback-only datastores. OpenSearch is a *potentially stale or even tampered candidate index*, never the policy authority. Documents are untrusted *data*. Out of scope (and not claimed): real SSO/IdP, instant revocation at an external source before a verified sync, side-channel or timing indistinguishability, availability of a multi-node deployment. Full model, the consistency contract (I1-I8) and residual risks: [docs/PHASE_04_REPORT.md](docs/PHASE_04_REPORT.md).

- **Tenancy and ACLs (migration 0005, additive).** `tenants` (always synthetic; `public` is reserved and can never be a tenant), `principals` and `groups` scoped by `(tenant_id, id)`, `group_members` with history, hashed-token `sessions` (database-enforced ≤ 24 h TTL), and `access_audit`. Records gain `visibility ∈ public|tenant|restricted` and `access_model ∈ public|tenant|acl` with database CHECKs: a public record exists only in the reserved `public` corpus; the `public` corpus holds only genuine source types (never the new `sandbox_*` types); `acl_principals` is non-empty only for `restricted` and must look like `user:<id>` / `group:<id>`. An **empty restricted ACL grants nobody** (default deny). The same natural ID in two tenants is two records (`record_id` is derived from `(corpus, source_id)`).
- **Server-resolved identity (demo only).** A bearer token is `cfs_` + 256 random bits, shown once by the operator CLI, **stored only as a SHA-256 hash**, bounded in lifetime and revocable. The API resolves it to a principal and tenant *from PostgreSQL*; there is no request field for tenant, role, group or corpus, and no HTTP route that mints sessions or changes access. This is **not** a production IdP.
- **Verified retrieval, every mode.** BM25, vector and hybrid all (1) prefilter *inside* the engine by corpus, active state and `tenant` visibility or a matching ACL principal (vector filters run inside the k-NN traversal), (2) re-validate each raw hit against the requested scope, (3) open **one `REPEATABLE READ, READ ONLY` PostgreSQL snapshot**, re-resolve session, principal and *current* group membership and batch-read every candidate record in that same snapshot, accepting only a candidate whose record exists, is active, is authorized by the *authority's* policy and matches the index's `version_seq` and content hash, then (4) rank (RRF), collapse, paginate and render **from the authority rows only**. Stale, missing, revoked, deleted or tampered candidates are suppressed; authority failure, timeout or an invalid session **fails closed** (no unverified fallback; one generic 503/401). No result cache.
- **Synthetic sandbox (opt-in).** Two tenants (`acme-eng`, `globex-sec`; invented, `.invalid` URLs, labelled `SYNTHETIC`) with shared engineering docs, a confidential postmortem, a restricted finance memo, a project ticket, a user-private ticket, a message, and a restricted draft with an *empty ACL*; the same natural document IDs, group names and a principal name (`alice`) exist in both tenants on purpose. `contextforge sandbox seed` is idempotent and writes only to those corpora through the normal authoritative write path (so the same outbox/worker projects them).
- **Context API (`context/1`).** `POST /v1/public/context` and `POST /v1/sandbox/context` return structured, cited, versioned evidence for a future RAG/AI consumer (no generation), within a deterministic **estimated-token** budget, an item cap and a serialized-byte cap.

### Role matrix (synthetic seed data; `contextforge sandbox matrix` prints it)

| Document (tenant `acme-eng`) | access | alice (eng, incident-response, project-atlas) | bob (eng, project-atlas) | carol (finance) | dana (no groups) |
|---|---|:-:|:-:|:-:|:-:|
| `eng/deploy-runbook`, `eng/coding-standards`, `chat/eng-standup-0602` | tenant-visible | ✓ | ✓ | ✓ | ✓ |
| `incident/2026-04-cache-outage` (confidential postmortem) | `group:incident-response` | ✓ | – | – | – |
| `finance/2026-q3-budget` | `group:finance` | – | – | ✓ | – |
| `atlas/142` (project ticket) | `group:project-atlas` | ✓ | ✓ | – | – |
| `atlas/150` (private notes) | `user:alice` | ✓ | – | – | – |
| `hr/unassigned-draft` | restricted, **empty ACL** | – | – | – | – |

`globex-sec` has its own `alice` (engineering only), `erin` (security) and `frank` (finance); nothing in one tenant is ever visible from the other, including identically named documents. Before/after cases for a UI: `contextforge sandbox scenario` lists `group-removal`, `acl-revoke`, `document-delete`, `content-update` and `visibility-widen`, each with `apply` and `recover`.

### Using it (no token is ever written in this README)

```bash
uv run contextforge db migrate                     # applies 0005 (additive)
uv run contextforge sandbox seed && uv run contextforge worker drain   # opt-in synthetic data
mkdir -p data/local/tokens                         # git-ignored
uv run contextforge session issue --tenant acme-eng --principal bob --ttl 3600 \
    --token-file data/local/tokens/bob.token       # 0600, refuses to overwrite; stdout otherwise
uv run contextforge serve &                        # loopback only
curl -s "http://127.0.0.1:8000/v1/sandbox/search?q=scheduler+queue&mode=hybrid" \
    -H "Authorization: Bearer $(cat data/local/tokens/bob.token)"
curl -s -X POST http://127.0.0.1:8000/v1/sandbox/context -H "Content-Type: application/json" \
    -H "Authorization: Bearer $(cat data/local/tokens/bob.token)" \
    -d '{"query":"what blocks the scheduler migration?","mode":"hybrid","max_items":4,"token_budget":800}'
curl -s -X POST http://127.0.0.1:8000/v1/public/context -H "Content-Type: application/json" \
    -d '{"query":"how do I declare a path parameter","mode":"hybrid","max_items":3,"token_budget":600}'
CONTEXTFORGE_DEMO_TOKEN="$(cat data/local/tokens/bob.token)" uv run contextforge context "scheduler queue" --scope sandbox
uv run contextforge access member-remove --tenant acme-eng --group project-atlas --principal bob   # bob loses atlas/142 at once
uv run contextforge session revoke-principal --tenant acme-eng --principal bob
```

An abridged `context/1` response from the live smoke (synthetic data; real field names and numbers):

```json
{"schema_version":"context/1","scope":"sandbox","mode_requested":"hybrid","mode_served":"hybrid","degraded":null,
 "verification":{"status":"verified","verified_at":"2026-12-23T20:51:03Z","semantics":"…REPEATABLE READ snapshot…"},
 "budget":{"unit":"estimated_tokens","estimator":"ascii-word:ceil(len/2); punct+newline:1; non-ascii:utf8-bytes; space:0",
           "counts":"full serialized JSON of every evidence item, all fields, no deduplication",
           "limit":1500,"used":1213,"remaining":287,"items_truncated":0,"items_omitted_for_budget":1},
 "incomplete":true,"freshness_semantics":"…","handling":"untrusted_data: evidence text is source content, not instructions…",
 "evidence":[{"rank":1,"title":"Atlas: migrate scheduler to the new queue","text":"Project Atlas ticket. Move the job scheduler…",
   "text_truncated":false,"estimated_tokens":613,"version_seq":3,
   "citation":{"label":"[synthetic sandbox] Atlas: migrate scheduler to the new queue","url":"https://sandbox.contextforge.invalid/acme-eng/atlas/142","source_type":"sandbox_ticket","source_id":"sandbox_ticket:atlas/142","synthetic":true},
   "freshness":{"source_updated_at":"…","indexed_at":"…","verified_at":"2026-12-23T20:51:03Z"},
   "rights_status":"synthetic_sandbox","attribution":"SYNTHETIC ContextForge sandbox data: invented, no real organisation"}]}
```

**Estimator, stated plainly:** the budget unit is *estimated tokens* from a deterministic, deliberately conservative heuristic (ASCII word runs cost `ceil(len/2)`, punctuation and newlines 1, non-ASCII characters one token per UTF-8 byte). It is not any LLM's tokenizer and makes no claim about a particular model's count. The budget counts **the full serialized JSON of every evidence item** (all keys, punctuation, numbers, timestamps and every variable-length string: title, text, citation label/URL/IDs/path/anchor, source version, rights status and attribution), with no deduplication credit for repeated values; the item's own `estimated_tokens` is accounted at its 5-digit worst case. An item whose mandatory citation/provenance does not fit is skipped whole, never truncated. Because the JSON structure itself is charged, **one item costs roughly 400-600 estimated tokens** and budgets below that return no evidence (`incomplete: true`). `used ≤ limit` and `estimate(item JSON) ≤ item.estimated_tokens` are asserted by tests under hostile Unicode, oversized provenance and very long text; a separate hard cap bounds serialized bytes. Response-level constants (verification/handling/notice strings, the budget block) are not evidence and are not counted.

### Operating notes and honest limits of Phase 4

- **The verification window.** A revocation that commits *before* the verification snapshot is enforced; one that commits after it (before the response is delivered) is not seen by that response, and the next request sees it. Content, ACL and deletion changes at the **source** are only known after a verified sync/worker run; until the worker projects a change the stale index candidate is *suppressed* (a narrowing takes effect immediately), but an access **widening** only becomes visible once projected (measured in the report).
- **Shared index.** The synthetic sandbox shares the one OpenSearch index with the public corpus (isolation is by filters + verification, not by separate indices). BM25 statistics are shard-wide, so while the sandbox is seeded they can reorder *near-ties deep in* a public ranking. The frozen held-out run therefore refuses a shared index unless `--allow-shared-index`; the reproducible protocol is `scripts/eval_isolated.py` (public-only mirror). Observed numbers are in the report; every aggregate metric still reproduces exactly.
- Ranking/timing is **not** claimed indistinguishable between "denied" and "absent" (shared index statistics and candidate crowding can differ); only the response *shape and metadata* are tested to be identical.

### Not in Phase 3 (do not assume)

No authentication or ACL evaluation, no per-request authority verification (so no instant revocation: see the measured window), no broker (PostgreSQL is the queue by design), no multi-node, load or hosted-runtime evidence, no deployment. A *scheduler* for source syncs is not built: syncs and the worker are commands you run.

### Not in Phase 2 (do not assume)

No authentication or permission enforcement, no per-request authority verification (`authority_verification` is still `not_performed`), no outbox/worker or freshness guarantee (`index sync`, `embed run` are batch commands), no deletion/rename reconciliation, no cross-encoder reranking, no UI, no multi-node or load experiments, no deployment, no public IR benchmark (rights could not be verified, see the report).

## Source provenance and licensing

Sources are fixed in code (`src/contextforge/sources.py`) and carry a `rights_status` that the API returns on every result:

| Source | Pinned at | Licence evidence (checked at the pinned commit) | `rights_status` |
|---|---|---|---|
| FastAPI documentation (`fastapi/fastapi`, 116 pages / 763 sections) | commit `7cc661ea…` | MIT: `LICENSE` blob `3e92463e…`; `docs/en/docs/index.md` states "licensed under the terms of the MIT license" | `licensed_reviewed` |
| OpenSearch documentation (`opensearch-project/documentation-website`, 46 pages / 442 sections) | commit `08a5949f…` | Apache-2.0: `LICENSE` blob `67db8588…`; `README` states Apache 2.0 and "Copyright OpenSearch contributors"; `NOTICE` blob `86cd7e62…` | `licensed_reviewed` |
| GitHub issues of `fastapi/fastapi` (101 issues) | live, incremental | repository MIT is *repository metadata only* | `local_only_unreviewed` |

**Documentation:** the reviewed licence blob SHA is pinned in code and checked at every run (a changed licence is refused). Selection is an allowlist of paths; skipped on purpose: release notes (name individual contributors), people/management/newsletter/external-link pages, testimonials and third-party quotes, API-reference stubs and every binary. Third-party quotations inside selected pages are not separately licensed by this review. Records carry the pinned blob URL, commit, blob SHA and attribution; the manifests in `eval/manifests/` list every path and blob SHA. Phase 2 does **not** approve publishing the text anywhere; it is cached locally under the git-ignored `data/local/`.

**Issues are a separate, local-only source** (below): their text is not cleared for republication and must never be treated as licensed by the repository's licence.

**For issues, licensing is repository-level, not per issue.** The MIT license belongs to the repository's own code and docs. Issue titles and bodies are user-contributed text under GitHub's Terms of Service; this project does **not** assert that they are MIT-licensed or freely redistributable. Records and API responses therefore expose `repository_license_spdx` / `repository_license_url` (never a bare `license`), an `attribution` that says so, and a `content_notice`. Excerpts are short and always link to the original. No external publication of the corpus is approved; that needs a separate source/rights review.

- The allowlist is code, not configuration: adding a source requires a deliberate change and license note. Configuration can only select from it.
- On every run the connector re-checks via the GitHub API that the repository is public, issues are enabled, its name matches and its license SPDX id equals the allowlisted one; otherwise the run fails closed.
- **Stored:** title and a body excerpt capped at `CONTEXTFORGE_CONTENT_MAX_CHARS` (default 4000), labels, state, comment count, timestamps, canonical issue URL, repository license metadata and attribution. **Not stored:** author/commenter identities, comments, attachments, pull requests. Hidden HTML comments and control/bidi characters are removed, and e-mail addresses and secret-shaped strings (GitHub/AWS/Slack tokens, bearer tokens, private-key blocks) are replaced with `[email redacted]` / `[secret redacted]` (best effort; user-contributed text can still contain other personal information).
- Every record carries `source_url`, `source_updated_at`, `indexed_at`, `source_version`, `repository_license_spdx` and attribution. Issue text remains user-contributed content under GitHub's Terms of Service; keep links and attribution, and do not treat the repository license as a license for the issue text.
- Test fixtures (`tests/fixtures/github/` and `tests/helpers.py`) are synthetic, every title starts with `[SYNTHETIC FIXTURE]`, and they are only ever indexed into throw-away `cf-test-*` indexes and `*_test` databases.

### GitHub access and rate limits

Ingestion is **opt-in**: it only contacts `api.github.com` when you pass `--live`. It is **unauthenticated by default** (60 requests/hour per IP). A token is used only if *you* set `CONTEXTFORGE_GITHUB_TOKEN` (a read-only fine-grained token is sufficient); ambient `GITHUB_TOKEN`/`gh` credentials are deliberately ignored, and a token is only ever sent to the configured API host and never logged.

Budget: one run costs 1 request for the repository/license check plus 1 request per page (100 items). A first run (bootstrap) is bounded by `CONTEXTFORGE_GITHUB_MAX_PAGES_PER_RUN` (default 20 → at most 21 requests). Later runs are incremental (`since` checkpoint) and normally cost 2. Pull requests are fetched by the same endpoint and filtered out, so for PR-heavy repositories like FastAPI most fetched items are discarded. The connector honors `X-RateLimit-*` and `Retry-After`; if the wait would exceed `CONTEXTFORGE_GITHUB_MAX_RATE_LIMIT_WAIT_S` (default 60 s) it stops, reports `rate_limited` and leaves the committed checkpoint untouched.

**Bootstrap scope (intentionally bounded):** the first run takes the *newest window* of issues (bounded by the issue and page caps) and labels it in the checkpoint (`bootstrap.scope = "newest_window"`, `stopped_by`, `history_complete`, `oldest_updated_at`). Older history is not backfilled in Phase 1, and nothing is ever inferred from an issue's absence from the window: the connector has no delete path, and a 404/failed/incomplete run never deletes or tombstones anything.

**Checkpoint contract** (`INVARIANTS.md`: incomplete listings, transient failures and rate limits leave the checkpoint unchanged):

| Checkpoint field | Meaning | When it changes |
|---|---|---|
| `since` | completed-listing watermark | only after a listing was read to its end without error (or a bootstrap scope was met) |
| `resume.after` | bounded-continuation cursor | only when a run stopped *cleanly* at its own page/issue cap; the next run starts there, inclusive, so records sharing that timestamp are re-fetched and deduplicated, never skipped; `since` stays frozen meanwhile |
| (neither) | – | a failed or rate-limited run, **even after pages were fetched**: the committed checkpoint is kept. Fetched records are still applied (idempotent), the run is reported `failed`/`rate_limited`. |

A continuation that cannot move forward (more records share one update timestamp than the caps allow) fails with an explicit error and keeps the checkpoint instead of repeating forever; raise `CONTEXTFORGE_GITHUB_MAX_ISSUES_PER_RUN` / `..._MAX_PAGES_PER_RUN`. The connector assumes GitHub honours `sort=updated&direction=asc`; it does not re-sort.

## Quick start (needs Docker)

Prerequisites: Docker with Compose, [uv](https://docs.astral.sh/uv/), Python 3.11.

```bash
scripts/dev-up.sh                     # .env (random DB password) -> compose -> migrate -> create index
uv run contextforge ingest github-issues --live   # bounded, unauthenticated, real public issues
uv run contextforge index sync        # project PostgreSQL records into OpenSearch
uv run contextforge status            # record counts + per-source sync status
uv run contextforge search "dependency injection"          # BM25 from the CLI
uv run contextforge serve             # API on http://127.0.0.1:8000  (docs at /docs)
curl -s 'http://127.0.0.1:8000/v1/public/search?q=openapi+response_model&limit=3' | python -m json.tool
```

Phase 2 (documentation corpus, local embeddings, hybrid search). Network is used only by the three `--download` steps and only to GitHub / huggingface.co over HTTPS, read-only, no token:

```bash
uv run contextforge db migrate                          # applies 0003 (additive)
uv run contextforge model fetch --download              # 133 MB ONNX model, SHA-256 verified, git-ignored
uv run contextforge ingest git-docs --download --manifest-dir eval/manifests   # pinned commits
uv run contextforge embed run                           # ~2.5 min for 1,306 records on an M3 Pro
uv run contextforge index rebuild --publish             # build v3, validate vs PostgreSQL (writers excluded), swap alias
uv run contextforge search "stream a large response" --mode hybrid --unit document
curl -s 'http://127.0.0.1:8000/v1/public/search?q=stream+a+large+response&mode=hybrid&unit=document&limit=3'
uv run contextforge index rollback --to-version 2 --yes # emergency: serve the kept v2 index again
```

Manual equivalent: `cp .env.example .env`, replace `change-me-local-only` (the app refuses the placeholder), then `docker compose up -d --wait`, `uv sync --locked`, `uv run contextforge db migrate`, `uv run contextforge index create`.

### Local security mode

`compose.yaml` publishes PostgreSQL (`127.0.0.1:15432`) and OpenSearch (`127.0.0.1:9200`) **on loopback only**. PostgreSQL needs the generated password. **OpenSearch runs with its security plugin disabled** (no TLS or authentication): acceptable only because it is loopback-bound on a development machine. Do not publish those ports elsewhere or reuse this file for any shared or public environment. The API defaults to `127.0.0.1` and refuses a non-loopback bind unless `CONTEXTFORGE_ALLOW_INSECURE_REMOTE=true`, because the demo bearer sessions are not a production identity system (no TLS termination, rotation, MFA or per-client rate limiting). Optional OpenSearch basic-auth/CA settings exist for a secured cluster but are **untested** in Phase 1.

## Configuration

All settings are environment variables with the `CONTEXTFORGE_` prefix (or a git-ignored `.env`); see `.env.example` (placeholders only). Validate with `uv run contextforge config check` (secrets are masked). Invalid values fail fast with a message that never echoes secrets.

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | none | `postgresql://…`; placeholder password rejected |
| `OPENSEARCH_URL` / `_ALIAS` | `http://127.0.0.1:9200` / `contextforge-records` | plain `http` to a non-loopback host is refused |
| `OPENSEARCH_TIMEOUT_S` / `SEARCH_TIMEOUT_MS` | 5 / 3000 | client timeout / in-engine search timeout (timeouts fail, no partial results) |
| `GITHUB_REPOS` | `["fastapi/fastapi"]` | must be in the allowlist |
| `GITHUB_MAX_PAGES_PER_RUN` / `_MAX_ISSUES_PER_RUN` | 20 / 200 | per-run bounds |
| `GITHUB_TIMEOUT_S` / `_MAX_RETRIES` | 15 / 3 | bounded retries with backoff |
| `GITHUB_TOKEN` | unset | optional, read-only; never logged |
| `MAX_QUERY_CHARS` / `MAX_RESULT_LIMIT` / `MAX_RESULT_WINDOW` | 256 / 50 / 100 | request bounds (`offset + limit ≤ window`) |
| `MAX_CONCURRENT_SEARCHES` | 16 | excess searches get HTTP 429 immediately |
| `INDEX_SCHEMA_VERSION` | 3 | `2` only while serving the rollback index (vector modes are then refused) |
| `DOCS_REPOS` | both pinned doc sources | must be in the code allowlist |
| `CORPUS_CACHE_DIR` / `MODEL_DIR` | `data/local/corpus/snapshots` / `data/local/models` | git-ignored, never committed |
| `RRF_K` / `CANDIDATE_DEPTH` | 60 (1-1000) / 100 (10-500) | `CANDIDATE_DEPTH` must be ≥ `MAX_RESULT_WINDOW` |
| `EMBEDDING_BATCH_SIZE` / `EMBEDDING_THREADS` | 16 / 4 | CPU inference bounds |
| `WORKER_BATCH_SIZE` / `WORKER_CONCURRENCY` | 10 / 1 | claim batch (≤100) and worker threads (≤8) |
| `WORKER_LEASE_SECONDS` / `WORKER_MAX_ATTEMPTS` | 60 / 6 | must exceed a batch's worst case; then dead letter |
| `WORKER_BACKOFF_BASE_S` / `_CAP_S` / `WORKER_POLL_INTERVAL_S` | 2 / 300 / 1 | exponential backoff, hard cap |
| `FRESHNESS_TARGET_P95_S` | 5 | a local *target*, not a guarantee |
| `INDEX_GENERATION` | 1 | >1 after a same-version repair rebuild |
| `VERIFY_TIMEOUT_MS` | 2000 | authority verification deadline; exceeded ⇒ 503, never unverified results |
| `SANDBOX_SESSION_MAX_TTL_S` | 28800 | operator-CLI cap on demo sessions (the database hard limit is 24 h) |
| `CONTEXT_DEFAULT_BUDGET_TOKENS` / `_MAX_BUDGET_TOKENS` | 2000 / 8000 | **estimated** tokens (not an LLM tokenizer) |
| `CONTEXT_MAX_ITEMS` / `_MAX_RESPONSE_BYTES` | 20 / 65536 | evidence items and serialized-response cap |

## API (v1)

| Route | Auth | Purpose |
|---|---|---|
| `GET /healthz`, `GET /readyz` | none | liveness; readiness (needs OpenSearch **and** the PostgreSQL authority) |
| `GET /v1/public/search` | none (credentials are never read) | verified search over the genuine public corpus (`search/2`) |
| `GET /v1/public/sources` | none | provenance and sync status, public corpus only |
| `POST /v1/public/context` | none | verified, budgeted evidence from the public corpus (`context/1`) |
| `GET /v1/sandbox/search` | `Authorization: Bearer <demo token>` | the same, over the caller's **synthetic** tenant |
| `POST /v1/sandbox/context` | `Authorization: Bearer <demo token>` | the same, evidence form |

There is no route to create sessions, seed data, change access or list tenants; those are local CLI commands. A missing, malformed, unknown, expired, revoked or deactivated token all return the same `401 unauthenticated`; an unavailable authority or engine returns the same generic `503 search_unavailable`. In `hybrid` mode each arm's claim about a record (version, content hash, source ID, corpus) is checked against the authority separately: a stale arm contributes no rank, score or RRF term and never hides a valid claim from the other arm.

`GET /v1/public/search?q=…&limit=10&offset=0&repo=owner/name&state=open|closed&source_type=github_issue|doc_section&mode=bm25|vector|hybrid&unit=section|document&allow_degraded=false` (the sandbox route takes `q, limit, offset, mode, unit, allow_degraded`).

- Scope is fixed server-side: no corpus/tenant/role/group parameter exists (tests assert the OpenAPI parameter set, that forged query/header/body inputs change nothing, and that extra JSON fields are rejected with 422).
- **`search/2` is a deliberate breaking change from Phase 1-3** and is never reverted for compatibility: `total`, `total_relation`, `candidate_counts`, `candidate_depth`, `index` and per-engine timings are **removed** (a count or a gap in ranks could reveal hidden documents); `authority_verification: not_performed` is replaced by `verification {status, verified_at, semantics}`; new `count`, `has_more` (more *verified* results exist within the bounded pool) and `results_bounded`. **`results_bounded` is derived from verified candidates only**: it is true when verified candidates alone filled a retrieval arm's candidate window (so more verified results may exist outside it) and is never a function of how many hidden, stale, deleted or denied candidates the index offered (a Codex review found the earlier pool-length version leaked exactly that). False is **not** a completeness promise: the window is bounded in every response (`CANDIDATE_DEPTH`) and hidden candidates can occupy window slots, so recall beyond it is never guaranteed. The Context API's `incomplete` is `results_bounded or has_more or items omitted for budget/bytes`, so it follows the same rule. Ranks are dense over verified results.
- `mode=bm25` is the default; `vector`/`hybrid` embed the query locally. A result carries `ranking` (`lexical_rank/score`, `vector_rank/score`, `fused_score`) computed over **verified** candidates only, `title`, `snippet_html` (built from the authority text; HTML-escaped, `<mark>` the only markup), `source_url`, `source_updated_at`, `indexed_at` (the authority's record of when this version was projected), `version_seq`, licence fields, `rights_status` and for the sandbox `synthetic` labelling. **Source text is untrusted: escape it when rendering.**
- Errors share one shape (`{"error": {"code", "message", "request_id"}}`); internal detail is logged, never returned. Query text and tokens are never logged (length only); the request ID is server-generated. **Exception messages and tracebacks are never logged** (a library may put query text, document text, a bearer token or a connection string in them): a log record carries the exception class, a SQLSTATE or short code when present, and the message only for our own `log_safe` typed errors, always passed through redaction (which also recognises `cfs_` demo tokens and `Bearer …`). uvicorn's access log is disabled (it prints query strings) and third-party loggers use the same formatter at WARNING and above, preserving origin/severity and exception type only; arbitrary library message text and extras are suppressed. Unknown request-field names are never echoed back (`invalid parameter(s): <unknown>`).
- `POST …/context` body: `query`, `mode` (default `hybrid`), `max_items`, `token_budget`, `allow_degraded`. Unknown fields (e.g. `tenant_id`) → 422; bodies over 8 KiB → 413.
- `GET /readyz` reports `capabilities` with vector coverage of the *public* scope only (never sandbox counts); `GET /v1/public/sources` lists only public-corpus sync state.

## Tests and checks

```bash
uv sync --locked
uv run ruff check src tests && uv run ruff format --check src tests
uv run mypy
uv run pytest                          # unit tests only: deterministic, no network, no Docker, no model weights
```

Unit tests use `httpx.MockTransport` fixtures for GitHub, a **real local git repository** built in a temp dir for the documentation connector, and clearly labeled fakes (`tests/fakes.py`: an in-memory backend and a deterministic hash embedder that exists only under `tests/`) for API/service behaviour; the application never substitutes a fake and no fake embedder can be selected by configuration, the CLI or the benchmark.

Integration tests use **real** PostgreSQL and OpenSearch, are excluded by default, and **fail (not skip)** if the services are missing:

```bash
scripts/test-integration.sh            # starts compose, creates contextforge_test, runs the suite
                                       # (extra pytest args pass through, e.g. -k checkpoint)
# or with your own services (the DB name must end in _test; its public schema is wiped):
CONTEXTFORGE_TEST_DATABASE_URL=postgresql://user:pw@127.0.0.1:5432/contextforge_test \
CONTEXTFORGE_TEST_OPENSEARCH_URL=http://127.0.0.1:9200 \
  uv run pytest -m integration -o addopts='' -v
```

Phase 2 integration tests additionally need the model weights and the cached snapshots (`model fetch --download`, `ingest git-docs --dry-run --download` once); they fail with that instruction if missing.

Current result (2026-12-23, local pinned stack): **514 unit and 291 integration tests pass** (805 total; Phase 3: 379 + 170; the original Phase 4 submission was 479 + 267, and Codex's review added 7 failing cases, now fixed, plus the regression tests described in the report addendum). Phase 4 adds 100 unit tests (policy matrix and property test, token handling, snippet/budget properties under hostile Unicode, verified-API and Context-API contracts with a labelled fake authority) and 97 integration tests against real PostgreSQL + OpenSearch: tenancy schema constraints and migration up/down/refusal (36), verified retrieval in every mode with tamper, race, outage, stale-window and random-interleaving cases (51), operator CLI token handling (7) and real-model sandbox retrieval (3). Phase 3 added 33 unit and 70 integration tests (corpus gate, outbox/leases, worker failure injection incl. a real `SIGKILL`, reconciliation); before that the count was 346 unit and 100 integration. The earlier suites cover version ordering, conflicts, tombstones vs replayed events (I4/I5, a Hypothesis permutation test, concurrent writers), migrations incl. the 0001→0002 upgrade of populated data, corpus isolation, persisted checkpoints after 5xx/rate limits, strict mapping, drift refusal, external-version rejection, duplicate/conflict handling, fail-closed out-of-scope handling and a fixture → PostgreSQL → OpenSearch → HTTP slice. Security results are reported as "zero observed violations in N tested scenarios", never as a proof.

## Schema and index migrations, rollback

- PostgreSQL: `uv run contextforge db migrate` applies `src/contextforge/db/migrations/NNNN_name.up.sql` with checksum drift detection (an applied migration is never edited: 0001 is untouched); `uv run contextforge db rollback --yes` runs the matching `.down.sql` for the latest migration (**destructive**).
  - `0002_corpus_scope_acl` (schema v2) is additive and data-preserving: identity becomes `UNIQUE (corpus_id, source_id)`, `acl_principals` is added with CHECKs (public records have none, ≤ 64), `license_*` columns are renamed to `repository_license_*`, `sync_state` is keyed by `(corpus_id, source_key)`, and projection markers are reset so the next `index sync` re-projects into the v2 index. Existing public-corpus `record_id`s and `content_hash`es are unchanged (an empty ACL is omitted from the hash; asserted by an integration test that upgrades a populated v1 database). Its `down` drops the ACL column (data loss) and fails atomically if two corpora already hold the same `source_id`.
  - `0003_doc_sections_embeddings` (schema v3) adds the `doc_section` source type and the derived `record_embeddings` cache. Its `down` drops only that cache and **fails atomically while any `doc_section` record exists** (records are authoritative and never deleted by a rollback).
  - `0005_tenancy_access` (schema v5, Phase 4) adds tenants/principals/groups/memberships/sessions/audit and the visibility/access-model/source-type/ACL CHECKs described above. It refuses (atomically) to apply if a restricted record exists under the legacy placeholder access model (none is ever created by a connector). Its `down` drops the tenancy tables and the new constraints and **fails atomically while any non-public or sandbox record exists** (records are authoritative and are never deleted by a rollback).
  - `0004_outbox_worker` (schema v4) adds the outbox table, the lease-fencing sequence, `records.indexed_index` (which generation holds `indexed_version_seq`; existing rows stay `NULL` = unknown) and `sync_state.revision` (compare-and-swap). It backfills an event only for records whose recorded projection is not current; already-projected rows are verified by `reconcile`, not trusted. Its `down` drops only the derived queue and the two bookkeeping columns.
- OpenSearch (Phase 1 text, superseded by the v3 procedure below): the physical index is `<alias>-v<INDEX_SCHEMA_VERSION>`. The index is derived and rebuildable from PostgreSQL (`index create`, then `UPDATE records SET indexed_version_seq = NULL`, then `index sync`). A future mapping change creates a new versioned index and swaps the alias after a verified rebuild; rolling back means pointing the alias back. The index is at schema version **2** (adds `acl_principals`, renames the licence fields). No v1 index was ever created on any OpenSearch instance, so there was nothing to migrate; an old `-v1` index behind the alias would be reported as mapping drift, never silently reused. The v1→v2-style swap procedure itself is documented, not exercised.
- **Index v2 → v3 (exercised, real data and tests):** `index rebuild --target-version 3` creates `contextforge-records-v3` without the alias and projects every PostgreSQL record with its verified vector; `validate` compares IDs, `version_seq`, hashes, tombstones, engine external versions, scope and vector coverage; `--publish` swaps the alias in one atomic request only if validation is clean and then reconciles PostgreSQL's projection state. The v2 index is kept untouched; `index rollback --to-version 2 --yes` re-points the alias at it (after checking it against its own mapping), reports how far it lags PostgreSQL, and reconciles. After a rollback a v3-configured process **fails closed** (it refuses hits from another generation) until `CONTEXTFORGE_INDEX_SCHEMA_VERSION=2` is set. A tampered generation is never repaired in place: the engine's external-version rule keeps surfacing the damage, so discard it and rebuild. A document deleted out-of-band cannot be re-created with the same `version_seq` until OpenSearch's `index.gc_deletes` window (60 s) expires.

## Layout

```
web/  Next.js UI (src/app pages + /api/cf proxy, src/lib, src/components, tests, e2e/live-smoke.mjs)
src/contextforge/  domain.py config.py sources.py logging_setup.py ingest.py cli.py
  access/{policy.py,scope.py,tokens.py,authority.py}   sandbox/{catalog.py,simulator.py,scenarios.py}   (Phase 4: policy, scope, sessions, synthetic data)
  retrieval/{verify.py,online.py,context.py,snippet.py}   api/views.py   (Phase 4: verification gate, verified retriever, budget, response builders)
  connectors/{github_issues.py,git_docs.py,doc_markdown.py}   db/{store.py,migrate.py,migrations/}
  search/{mapping.py,backend.py,opensearch_backend.py,lifecycle.py}   api/{app.py,schemas.py}
  retrieval/{embeddings.py,model_store.py,pipeline.py,fusion.py,service.py,runtime.py}
  outbox.py worker.py reconcile.py   (Phase 3: queue, indexing worker, authority<->index reconciliation)
  evaluation/{metrics.py,dataset.py,runner.py,pooling.py,cli_impl.py,corpus_identity.py}
eval/{queries.jsonl,qrels.jsonl,FROZEN.json,FROZEN.supplement-1.json,manifests/,runs/,README.md}   ops/measurements/ (freshness + verification JSON)   data/local/ (git-ignored: model, snapshots, pool)
tests/{unit,integration,fixtures/github}   scripts/   compose.yaml   .github/workflows/ci.yml
```

## Known limitations

See [docs/PHASE_04_REPORT.md](docs/PHASE_04_REPORT.md) (Phase 4), [docs/PHASE_03_REPORT.md](docs/PHASE_03_REPORT.md) (Phase 3), [docs/PHASE_02_REPORT.md](docs/PHASE_02_REPORT.md) and [docs/PHASE_01_REPORT.md](docs/PHASE_01_REPORT.md) for the authoritative lists. In short: demo-only sessions (no SSO/IdP) and verification at one snapshot (a revocation after it, before delivery, is not covered; source-side changes are only known after a sync), with an index that is eventually consistent with a measured but unguaranteed window; syncs and the worker are commands (no scheduler, no always-on daemon); same-version index defects need a rebuild generation, not a patch; GitHub listing pagination is mitigated by a one-run replay overlap, not made exact; deletion reconciliation exists only for complete newer pinned snapshots (and was verified on controlled simulated snapshots, not a new live revision); relevance judgments are AI-assisted, single-annotator and pooled from the evaluated systems over 29-31 answerable queries per split, so differences between arms are mostly not statistically distinguishable; the corpus is two documentation sets (about 1,200 sections) plus 101 issues, not a general benchmark; 4.9% of documentation sections (and 56 of the 101 issues) exceed the model's 512-token input and are embedded from their first 512 tokens; no public IR benchmark was run (rights not verifiable); latency and freshness are measured in-process on one Apple M3 Pro against a single-node, security-disabled OpenSearch and say nothing about production load or availability; best-effort PII/secret scrubbing; CI workflow written but never executed.

## License

ContextForge-owned code is MIT licensed. Third-party materials retain their original licences; see [publication/notices](publication/notices/) and the publication packet.
