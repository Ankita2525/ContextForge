# ContextForge: a technical case study

*A local-first retrieval system built to be trusted, with the measurements and limits stated next to the claims.* Every number below comes from an artifact in this repository; the caveats are part of the result.

## The problem

Engineering knowledge is scattered across documentation, issues and internal tools, and an assistant or a person who searches it needs more than "relevant text": the answer must be **current** (not an index entry from last week), **authorized** (nobody sees what they may not), and **explainable** (why this result, from where, at what version). General web search provides none of that for a specific corpus, and a vector database alone provides ranking but not versioning, deletion semantics or access control.

## What was built

```
pinned git commit ─► connector ─► PostgreSQL (authority) ─► outbox ─► worker ─► OpenSearch (derived index)
 (licence blob          bounded,      versioned records,       one row     leases,      BM25 + vectors,
  re-checked)           deterministic tombstones, history      per change  fencing,     strict mapping,
                        IDs                                                retries      generations + alias swap
                                                                              │
 query ─► embed (local ONNX) ─► candidates (BM25 / k-NN / hybrid RRF) ◄───────┘
                                      │
                                      ▼
            ONE read-only REPEATABLE READ snapshot in PostgreSQL: session, principal, groups,
            current records ─► drop anything stale / unauthorized ─► snippets + provenance
                                      │
                         verified search API · Context API (token-budgeted evidence) · web UI
```

* **PostgreSQL is the authority; OpenSearch is only a candidate index.** Nothing from the index reaches a client until each candidate has been re-read from the authority in a single snapshot and its version, hash and access decision confirmed. If the authority is unavailable the API returns 503 instead of an unverified result (measured: 831 of 831 requests failed closed during a 10 s database outage; none were served).
* **Versioned ingestion.** Records have deterministic corpus-scoped IDs, per-record monotonic versions, tombstones that are versions too (a replayed old upsert cannot resurrect a deleted record), and an older snapshot can never overwrite newer state.
* **Transactional outbox and worker.** The record and its index event commit together. Workers claim with `SKIP LOCKED`, fence expired leases, re-read the *current* authority version rather than trusting an event, back off with jitter and dead-letter with reasons. A real `SIGKILL` between index write and acknowledgement recovers idempotently. Reconciliation compares authority and index and repairs what is safe; index generations are rebuilt, validated against PostgreSQL and published with one atomic alias swap.
* **Ranking.** BM25 (identifier-aware analysis was tested as an experiment), vector search with a pinned local `bge-small-en-v1.5` ONNX model, and hybrid reciprocal-rank fusion. A semantic request is never silently turned into a lexical one.
* **Isolated sandbox.** Synthetic organizations, groups and access changes (clearly labelled, never in the public corpus) make permission and freshness behaviour testable without private data.
* **Context API.** Ranked, verified evidence packed into a token budget for AI applications, with a UI to inspect what was and was not included and why.

## The corpus, and why it is small on purpose

Real, permitted documentation at pinned commits: 1,205 sections of 162 pages (FastAPI, MIT; OpenSearch documentation, Apache-2.0) plus 101 public issue excerpts kept local-only. Licence blobs are re-hashed against the reviewed SHA before any ingest. A small, fully understood corpus allowed a **frozen, pre-registered evaluation** (66 queries, dev/held-out split, AI-assisted single-annotator judgments pooled from the arms under test; defined in `eval/README.md`).

## Keyword, semantic or hybrid? What the evidence supports

| nDCG@10 | BM25 | vector | hybrid | hybrid − BM25 (95% interval) |
|---|---:|---:|---:|---|
| dev (31 queries) | 0.754 | 0.739 | 0.844 | +0.090 (0.013 to 0.175) |
| held-out (29 queries) | 0.749 | 0.736 | 0.773 | +0.024 (−0.061 to 0.107) |

Hybrid is best on both splits, but on the held-out split the interval includes zero. **No superiority is claimed.** The dev split was also used for sensitivity checks (fusion constant, candidate depth) that did not change the configuration. Judgments are not independently human-verified.

## A distributed-systems experiment, honestly scoped

A documentation-only **public profile** has its own database (locked by constraints, triggers and a policy digest), a physically separate index (verified through the physical index, not a filtered alias), and an API that re-checks the lock and each record's eligibility inside every verification snapshot. On top of it, same-machine experiments (one API process, one PostgreSQL, 1 or 3 OpenSearch containers):

* All 13 predeclared load targets met on both topologies; hybrid at 16 clients: 52.5 req/s (1 node) vs 46.9 req/s (3 nodes), p95 366 vs 427 ms: **the cluster was not faster.** Beyond capacity the API sheds load (68.8–73.1% HTTP 429 at 32 clients) with no 5xx or timeout.
* Killing the node holding the primary shard (SIGKILL): 5,039 of 5,039 requests succeeded (longest gap 0.44 s); a graceful stop: 4,958 of 4,958.
* A restore reproduced the corpus identity and results.

These are short, single-trial runs on one machine. They say nothing about independent hardware, an availability percentage or production scale; the API and the database remain single instances.

## Review as a method

Each phase was independently reviewed (by Codex), and the reviews found real defects that were then fixed with regression tests: an admission-slot leak under load, a public-index check that counted through a filtered alias, a running API that kept serving a record that became ineligible, a database lock that accepted unreviewed rights, and configuration that differed from what had been validated. The corrections and the superseded measurements are kept side by side (`docs/PHASE_06_REPORT.md`).

## The public showcase (Phase 7)

Because a recruiter-facing link should not depend on a laptop or a free-tier database that sleeps, the public demo is a **static Snapshot-search site**: the same corpus, exported through a publication gate (explicit holds, licence-blob re-verification, deterministic export), with a compact inverted index and a BM25F engine that ranks every new query in the browser. It is labelled as a snapshot (version, commits, times), shows its ranking math, links every result to the exact upstream file, and refuses to show anything if any file fails its integrity check. On the dev split it scores nDCG@10 0.793 against 0.754 for the OpenSearch BM25 arm (interval includes zero; 78% of its top-10 documents were judged, so the figure is conservative, not superior). It cannot do semantic search, verification or live freshness, and says so. A free hosted *live* backend was investigated against the providers' own documentation and **not** recommended (`docs/DEPLOYMENT_OPTIONS.md`).

## What this project does not claim

Production readiness, high availability, independent-machine scaling, an uptime figure, real-time updates, protection against a malicious database superuser or a compromised host, or statistically established hybrid superiority. It is a local, reproducible engineering system whose guarantees are tested and whose limits are written down.

## Run it

```bash
scripts/dev-up.sh && uv run contextforge serve      # local verified stack (see README)
.venv/bin/python scripts/phase7_bundle.py            # build and review the static snapshot site
(cd web && npm run showcase:preview)                 # http://127.0.0.1:4173/contextforge-demo/
```
