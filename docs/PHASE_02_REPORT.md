# Phase 2 report: semantic retrieval and measured ranking

Date: 2026-12-22/23 (local clock). Implementation agent: Claude Sonnet 5.5. **Status: implemented and verified locally; awaiting Codex's independent review. Nothing was committed after the Phase 1 baseline, pushed or deployed.**

## Verdict

All Phase 2 deliverables were built and exercised against the real pinned Docker stack with genuine data: a license-reviewed documentation corpus (two pinned upstream snapshots, 1,205 sections), local embeddings with a pinned open model, real OpenSearch k-NN, BM25/vector/hybrid retrieval with application-level RRF, a verified v2→v3 index rebuild with atomic alias swap and a real rollback drill, and a frozen dev/held-out evaluation. 346 unit and 100 integration tests pass; lint, format, mypy and the lock check are clean.

**What the evidence does and does not show.** Hybrid retrieval is nominally the best arm on both splits, but the held-out advantage is small and not statistically distinguishable from BM25 at 29 queries (nDCG@10 0.773 vs 0.749, 95% CI of the paired difference [−0.061, +0.107]); the larger dev advantage (+0.090, CI excludes 0) did **not** replicate. Hybrid's MRR@10 was lower than BM25's on held-out (−0.054, not significant). No claim of "hybrid is better" is made; the honest statement is "no measurable difference at this sample size, with hybrid ahead on dev". Public IR benchmark: **not run** (rights not verifiable, see below). The gate is not self-declared closed.

## Phase 1 baseline and preservation

* After inspecting every candidate path (68 files; ignored: `.env`, caches, local review transcripts) and scanning for secrets/personal data (only the redaction code and its tests matched), one local commit was made: `5b0edc0 Phase 1 baseline: public lexical search vertical slice`. No remote exists; nothing was pushed.
* The running dev stack (PostgreSQL 16.16, OpenSearch 2.19.9, loopback only) and the owner's unrelated containers/PostgreSQL were left alone. Migration 0003 was applied to the dev database; the 101 existing issue records were fingerprinted before and after Phase 2's ingest: identical (`49d9b921…`, same IDs, hashes, versions). Migrations 0001/0002 are byte-for-byte unchanged (checksums verified by the runner).

## Corpus

| | FastAPI documentation | OpenSearch documentation |
|---|---|---|
| Repository / pin | `fastapi/fastapi` @ `7cc661ea2f63568045e62e654fb1f5dc7beabc71` (2026-12-22T21:11:46Z) | `opensearch-project/documentation-website` @ `08a5949fe06f4037577e6d778b6065c8aebcf282` (2026-12-22T14:45:04Z) |
| Licence (checked at the pinned commit) | MIT. `LICENSE` blob `3e92463e…`; `docs/en/docs/index.md`: "licensed under the terms of the MIT license"; no page in the selection states another licence | Apache-2.0. `LICENSE` blob `67db8588…`; README: "licensed under the Apache 2.0 License", "Copyright OpenSearch contributors"; `NOTICE` blob `86cd7e62…` |
| Selected | tutorial/, advanced/, deployment/, how-to/ and 8 top-level guides | vector-search (getting started, techniques, filtering, hybrid, specialised, 5 top-level pages) + full-text query pages |
| Pages / sections | 116 / 763 | 46 / 442 |
| Redactions | 10 (example e-mail addresses and one false-positive secret-shaped token) | 0 |

* **Total:** 162 pages, **1,205 sections**, plus the 101 pre-existing issues = **1,306 records** (0 tombstoned, 0 conflicts). Target was "several hundred to ~1,000"; this is slightly above because the OpenSearch pages are long. Median section 633 chars (FastAPI) / 1,163 (OpenSearch), max 1,799; 192 of the 1,205 sections are continuation parts (`~pN`) of an over-long section.
* **Skipped on purpose** (authoritative reasoning in `sources.py`): release notes (name individual contributors), fastapi-people/management/contributing/newsletter/external-links/help, `index.md` and `alternatives.md` (third-party testimonials), translations, `reference/` (mkdocstrings stubs), all binaries, and every OpenSearch directory outside the selection. A LICENSE/NOTICE blob that differs from the reviewed SHA refuses the run (unit-tested). Third-party quotations inside selected pages are *not* separately licensed by this review.
* **Rights limitations:** this phase does **not** approve publishing the text. `rights_status=licensed_reviewed` means "repository licence reviewed at the pinned revision"; it is not a legal opinion. GitHub issues stay `local_only_unreviewed` and are excluded from evaluation; their repository MIT licence is not treated as a licence for issue text.
* **Reproducible manifests:** `eval/manifests/*.manifest.json` list the commit, licence blobs and evidence, selection rules, every document path with blob SHA and section count, skip counts and a corpus fingerprint (`eec386d5…` FastAPI, `adfef2ad…` OpenSearch). Re-running `ingest git-docs --dry-run` yields the same fingerprints (deterministic IDs/chunking; unit-tested).
* **Version semantics:** `source_updated_at` = snapshot commit time (labelled `snapshot_commit_time` in each record); `source_version` = `git:<commit>:blob:<sha>:chunker1`; blob SHAs are never ordered. An older snapshot is refused outright and is also STALE record by record (integration-tested against PostgreSQL); sections missing from a newer snapshot are counted (`absent_from_snapshot`), never tombstoned.
* **Git safety (all unit-tested against a real local repo):** network only with `--download`; HTTPS to the allowlisted repo at a full SHA only; `protocol.allow=never`, no hooks, no global/system config, `core.symlinks=false`, no shell; only `100644` `.md` files under allowlisted prefixes (symlinks, executables, submodules, `..`, odd characters skipped and counted); every blob re-hashed against its git object ID; size/count/output caps; non-UTF-8 files skipped and counted; text cleaned of control/bidi characters, HTML comments and tags, secrets and e-mail addresses. `git ls-tree -l` was deliberately avoided (it triggers one lazy network fetch per blob; seen when exploring).

## Embedding model

| | |
|---|---|
| Model | `BAAI/bge-small-en-v1.5` @ `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a`, ONNX export from the model's own repository, 384-d |
| Licence | MIT: model card front matter `license: mit` and "## License … can be used for commercial purposes free of charge" (recorded in `ModelSpec.license_evidence`) |
| Safety | ONNX protobuf, no pickle, no `trust_remote_code` equivalent, CPU provider only, no keys, no paid inference; weights are fetched only by `model fetch --download`; five files pinned by SHA-256 + size (`onnx/model.onnx` `828e1496…`, 133,093,490 B) and re-verified on **every** load; symlinked/tampered/oversize files rejected |
| Recipe | passages `"{title}\n\n{content}"` ≤512 tokens, no prefix; queries `"Represent this sentence for searching relevant passages: "` + text ≤128 tokens; CLS pooling; L2-normalised (so cosine = dot) |
| Identity | model key `bge-small-en-v1.5@5c38ec7c405e+r1` (revision + recipe version) is stored with every vector, in the index `_meta`, and checked before any vector query or write; a vector from another model/dimension is refused, never mixed |
| Dependencies added (locked) | `onnxruntime 1.32.0` (≈80 MB installed), `tokenizers 0.23.3`, `numpy 2.4.6`; `tokenizers` pulls `huggingface-hub` and friends transitively (installed, never imported by ContextForge). No PyTorch |
| Measured (Apple M3 Pro, 12 cores, 19.3 GB) | model files on disk 130 MB; load + full SHA-256 verification 0.27–0.60 s; embedding job: 1,306 records in **143.4 s (9.1 records/s)**, 329,838 tokens, **115 inputs (8.8%) exceeded 512 tokens and were embedded from their first 512 tokens** (flagged in the cache): 56 of the 101 issues (long bodies, tracebacks) but only 59 of the 1,205 documentation sections (4.9%), peak RSS of the job 1.13 GB; API process RSS 76 MB at start → **299 MB** once the model is loaded → 267 MB after queries; query embedding ≈ 5–20 ms |
| Storage | vectors cached in PostgreSQL (`record_embeddings`, 1,306 × 1,536 B ≈ 2 MB, derived and rebuildable); v3 index 15.1 MB for 1,306 documents (vs 275 KB for the 101-issue v2 index) |

Coverage and staleness: 1,306/1,306 active records have a current embedding; a vector is "current" only for the exact record version and input fingerprint (changed text re-embeds, identical text only re-stamps metadata, tombstones are skipped, NaN/inf/non-unit/wrong-dimension vectors are rejected and nothing is stored: all integration-tested). `embed run --max-records` is a hard cap (a bug here was found and fixed, see below).

## Retrieval design (as implemented)

* **Arms.** `bm25` = the unchanged Phase 1 `multi_match` (`title^2`, `content`, english analyzer); `vector` = lucene-engine HNSW cosine k-NN with the scope filters applied *inside* the ANN search (an integration test proves 3 ineligible nearer documents do not consume `k`); `hybrid` = RRF.
* **RRF.** `fused(d) = Σ 1/(k + rank_a(d))` over arms that returned `d`; ranks 1-based; unweighted; `k = 60` (bounded 1–1000, configurable); duplicates within an arm count once at their best rank; ties broken by best per-arm rank, then ID; arm insertion order cannot change the result (Hypothesis property test). Raw arm scores are exposed per result but never fused.
* **Identical eligibility.** One filter builder (`scope_filters`) serves every arm: public corpus, public visibility, not tombstoned, plus optional narrowing filters. No corpus/tenant input exists; forged `corpus_id`/headers are ignored in every mode (tested in unit, HTTP and real-engine tests). Restricted, other-corpus, tombstoned and ACL-carrying documents that are *nearer* in vector space never appear, and an out-of-scope hit in **any** arm fails the whole response (503, no partial page, no count).
* **Honest totals.** Lexical section results keep the engine's `eq`/`gte`; vector, hybrid and document-collapsed results report `candidates` (the number considered, ≤ depth), never a global count. `/readyz` coverage counts only the public scope (a defect that leaked non-public counts was found and fixed).
* **Degradation.** Missing model, embedding failure, model/index mismatch or an index without vectors → 503 `semantic_unavailable` with a reason code, or, only with `allow_degraded=true`, lexical results labelled `retrieval: bm25_lexical` + `degraded{requested, served, reason}`. Lexical output is never labelled semantic.
* **Bounds.** query ≤256 chars (≤128 tokens embedded, truncation flagged), batch ≤64, depth 10–500, result window ≤100, concurrent searches ≤16, engine and client timeouts; no raw vectors or query text in responses or logs (tested).
* **Document aggregation.** `unit=document` keeps the best-ranked section per parent for every mode via one function.
* **Identifier experiment (dev only).** `bm25_ident` searches `title.ident`/`content.ident` (whitespace tokens + `word_delimiter_graph`, case/underscore/dot splitting). A real-engine test shows it finds `opentelemetry.sdk.trace` for the query `opentelemetry` where the baseline misses it, and splits `response_model_exclude_unset`.

## Index migration v2 → v3 and rollback (real stack)

Procedure and guarantees are in the README. Evidence on the dev stack:

1. `index rebuild --target-version 3` → `contextforge-records-v3` created **without** the alias; 1,306 indexed, 0 without a vector; validation: 1,306 PG records = 1,306 index docs, 0 missing/unexpected, 0 version/hash/tombstone/engine-version/scope mismatches, 1,306 vectors, 1,306 docs with the vector field. Alias still on v2 and v2 still serving 101 issues (verified between steps).
2. `--publish`: re-run was idempotent (1,306 `duplicate`), alias swapped atomically `[v2] → [v3]`, PostgreSQL projection state reconciled (101 unchanged, 1,205 updated), 0 pending.
3. **Rollback drill on real data:** `index rollback --to-version 2 --yes` → alias back on v2, v2 re-checked against its own mapping, lag reported (1,205 documentation sections not in v2), PostgreSQL state reconciled; Phase 1 lexical search (`CONTEXTFORGE_INDEX_SCHEMA_VERSION=2`) returned 3 issues for `opentelemetry` with `issues/16451` first, as the Phase 1 report recorded; a v3-configured process **failed closed** (`MappingDriftError`) instead of serving v2 hits under v3 labels. Then rolled forward again (idempotent rebuild, validate, publish). Final state: alias → v3, 0 pending, both indexes kept.
4. Integration tests reproduce this on disposable indexes, plus six tamper cases (document deleted, hash changed, `version_seq` changed, engine version changed, stray document, tombstone flag changed), an ACL/scope drift case, partial vector coverage, a planted same-version-different-hash document (reported as CONFLICT) and a report for another index: each leaves the alias untouched and refuses publication.

## Evaluation (central deliverable)

Protocol, annotation process and limitations: [eval/README.md](../eval/README.md). Summary: 66 queries (34 dev / 32 held-out; 31 / 29 answerable; 6 no-answer) written before looking at any retrieval output; 1,187 pooled judgments (72 grade-2, 78 grade-1, 1,037 grade-0) from **one AI annotator, no human annotator, not independently verified**; document-level unit; nDCG@10 (graded, linear gain), Recall@10 and MRR@10; paired percentile bootstrap (10,000 resamples, seed 20261222) on identical queries; config frozen (`eval/FROZEN.json`) before the single held-out run; `k=60`, depth 100.

### Dev split (n = 31 answerable)

| Arm | nDCG@10 | Recall@10 | MRR@10 |
|---|---|---|---|
| bm25 | 0.754 | 0.813 | 0.855 |
| vector | 0.739 | 0.881 | 0.774 |
| hybrid | 0.844 | 0.937 | 0.902 |

| Comparison (A − B) | Metric | Mean delta | 95% CI | better / worse / tie |
|---|---|---|---|---|
| hybrid − bm25 | mrr@10 | +0.047 | [-0.066, +0.167] | 5 / 3 / 23 |
| hybrid − bm25 | ndcg@10 | +0.090 | [+0.013, +0.175] * | 16 / 5 / 10 |
| hybrid − bm25 | recall@10 | +0.124 | [+0.043, +0.218] * | 7 / 0 / 24 |
| hybrid − vector | mrr@10 | +0.128 | [+0.045, +0.231] * | 8 / 0 / 23 |
| hybrid − vector | ndcg@10 | +0.105 | [+0.028, +0.197] * | 19 / 6 / 6 |
| hybrid − vector | recall@10 | +0.057 | [-0.027, +0.148] | 5 / 1 / 25 |
| vector − bm25 | mrr@10 | -0.081 | [-0.229, +0.063] | 5 / 8 / 18 |
| vector − bm25 | ndcg@10 | -0.015 | [-0.143, +0.106] | 13 / 14 / 4 |
| vector − bm25 | recall@10 | +0.068 | [-0.067, +0.197] | 8 / 5 / 18 |

`*` = the 95% interval excludes 0. "better/worse/tie" counts queries where the first arm beats/loses to/ties the second.

nDCG@10 by query type (dev):

| Query type (n) | bm25 | vector | hybrid |
|---|---|---|---|
| cross_source (4) | 0.788 | 0.717 | 0.778 |
| error_message (4) | 0.918 | 0.917 | 0.905 |
| exact_identifier (7) | 0.803 | 0.749 | 0.981 |
| how_to (7) | 0.799 | 0.853 | 0.832 |
| paraphrase (9) | 0.592 | 0.572 | 0.748 |

### Held-out split (n = 29 answerable), run once on the frozen inputs

| Arm | nDCG@10 | Recall@10 | MRR@10 |
|---|---|---|---|
| bm25 | 0.749 | 0.875 | 0.843 |
| vector | 0.736 | 0.874 | 0.764 |
| hybrid | 0.773 | 0.891 | 0.788 |

| Comparison (A − B) | Metric | Mean delta | 95% CI | better / worse / tie |
|---|---|---|---|---|
| hybrid − bm25 | mrr@10 | -0.054 | [-0.182, +0.070] | 4 / 6 / 19 |
| hybrid − bm25 | ndcg@10 | +0.024 | [-0.061, +0.107] | 13 / 10 / 6 |
| hybrid − bm25 | recall@10 | +0.016 | [-0.043, +0.075] | 3 / 2 / 24 |
| hybrid − vector | mrr@10 | +0.024 | [-0.059, +0.104] | 7 / 2 / 20 |
| hybrid − vector | ndcg@10 | +0.037 | [-0.014, +0.092] | 12 / 6 / 11 |
| hybrid − vector | recall@10 | +0.017 | [-0.014, +0.062] | 2 / 1 / 26 |
| vector − bm25 | mrr@10 | -0.079 | [-0.224, +0.074] | 4 / 7 / 18 |
| vector − bm25 | ndcg@10 | -0.013 | [-0.115, +0.086] | 13 / 12 / 4 |
| vector − bm25 | recall@10 | -0.001 | [-0.071, +0.068] | 3 / 3 / 23 |

nDCG@10 by query type (held-out):

| Query type (n) | bm25 | vector | hybrid |
|---|---|---|---|
| cross_source (4) | 0.887 | 0.838 | 0.859 |
| error_message (3) | 0.920 | 0.566 | 0.740 |
| exact_identifier (6) | 0.871 | 0.938 | 0.955 |
| how_to (7) | 0.813 | 0.956 | 0.968 |
| paraphrase (9) | 0.500 | 0.441 | 0.472 |

### Interpretation (hypotheses, not proven causes)

* **No reliable winner.** Every held-out interval includes 0. The dev gain of hybrid over BM25 (+0.090 nDCG@10, +0.124 Recall@10, intervals excluding 0) shrank to +0.024 / +0.016 on held-out. With ~30 queries per split a single split cannot separate arms that differ by a few points; the pooled picture (about 60 queries) favours hybrid slightly on nDCG/Recall and BM25 slightly on MRR.
* **Where each arm helps** (small per-type n: 3–9, treat as anecdotal): BM25 is strongest on error-message strings (0.92 vs 0.57 vector held-out) and ties on cross-source; vector and hybrid are strongest on how-to questions (held-out 0.956/0.968 vs 0.813) and exact identifiers; paraphrases are hard for every arm (0.44–0.50 held-out) which was *not* the expected semantic win.
* **Failure analysis** (`eval/runs/*/failures.md`, 11 queries per split): the 384-d model often prefers generic overview pages on the highly self-similar OpenSearch documentation (e.g. q032 radial-search: BM25 rank 1, vector rank 8, hybrid rank 5); equal-weight RRF lets a weak arm dilute a correct hit from a strong one; error-message queries need exact string matching that the embedding blurs. 9 relevant documents were retrieved by no arm in its top 10.
* **Identifier-aware variant (dev experiment):** nDCG@10 0.673 vs 0.754 baseline (Δ −0.080, CI [−0.185, +0.031], not significant); it improved exact-identifier queries (0.964 vs 0.803) but hurt cross-source (0.415 vs 0.788), how-to (0.655 vs 0.799) and paraphrase queries because split sub-tokens match everywhere. It is **not** adopted, and the baseline is unchanged.
* **No-answer queries.** All three arms return confident-looking results. Top-1 scores overlap: vector 0.74–0.85 for the 6 no-answer queries vs 0.82–0.95 for answerable ones (a threshold that rejected every no-answer query would also reject 10 of 60 answerable ones); BM25 and RRF scores overlap similarly. There is no abstention mechanism and none is claimed.
* **Sensitivity (dev only, hybrid nDCG@10 / Recall@10):** RRF `k` 10 → 0.848 / 0.941, 30 → 0.844 / 0.937, 60 → 0.844 / 0.937, 100 → 0.842 / 0.937, 200 → 0.841 / 0.937 (flat; no change adopted, per the pre-declared ≥ 0.02 rule). Candidate depth 20 → 0.822 / 0.869, 50 → 0.835 / 0.905, 100 → 0.844 / 0.937; BM25 and vector also lose recall at lower depth because document aggregation needs enough sections. `judged@10` falls slightly below 1.0 off the pooled configuration (0.987–0.997), as expected.

### Latency (in-process, one request at a time, includes real OpenSearch round trips and query embedding for vector/hybrid, excludes HTTP/FastAPI overhead)

| Arm | dev p50 / p95 (ms) | held-out p50 / p95 (ms) | n per arm |
|---|---|---|---|
| bm25 | 19.9 / 24.5 | 20.3 / 24.9 | 170 / 160 |
| vector | 19.6 / 24.1 | 20.4 / 26.8 | 170 / 160 |
| hybrid | 39.6 / 47.8 | 41.4 / 49.3 | 170 / 160 |

Protocol: queries × 5 measured repeats after 2 discarded warm-up passes, arm order shuffled per query with a fixed seed (an earlier fixed-order run penalised whichever arm ran first and was replaced). Cold start: model load + SHA-256 verification 272–301 ms; the first semantic request in a fresh API process pays that once. Hardware: Apple M3 Pro, 12 CPUs, 19.3 GB, macOS 27 arm64, Python 3.11.15, onnxruntime 1.32.0 (CPU, 4 threads), single-node OpenSearch 2.19.9 (512 MB heap, security plugin disabled, loopback), Docker Desktop. Concurrency was 1, the corpus is 1,306 documents, and nothing here implies behaviour under load, on other hardware or on a free-tier host.

### Public IR benchmark: not run

BEIR's own README says it distributes datasets but does "not vouch for their quality or fairness, or claim that you have license to use the dataset" and leaves licence determination to the user; the Hugging Face mirrors (`BeIR/scifact`, `nfcorpus`, `arguana`, `scidocs`) all carry one blanket `cc-by-sa-4.0` label that I cannot reconcile with each upstream dataset's own terms from an authoritative source in this phase. Under the "skip ambiguous sources" rule no benchmark was downloaded or evaluated and no number is offered. To unblock: pick one dataset, verify its original licence from the dataset authors, then add a runtime downloader into an isolated `cf-bench-*` index (the evaluation harness is already source-agnostic).

## Real end-to-end evidence

* `contextforge search "how do I stream a large response without loading it in memory" --unit document --source-type doc_section` returned in `bm25` *Stream Data* (23.0), in `vector` *Custom Response … StreamingResponse* (0.868) and *Stream Data › A StreamingResponse with yield* (0.863), and in `hybrid` *Stream Data* first (fused 0.0318; lexical rank 1, vector rank 5).
* HTTP (real API process, loopback, real model, forged `X-Corpus-Id: tenant-a` and `corpus_id=tenant-a` sent on every call, no effect): `response_model_exclude_unset` → `https://github.com/fastapi/fastapi/blob/7cc661ea2f63568045e62e654fb1f5dc7beabc71/docs/en/docs/tutorial/response-model.md` (`licensed_reviewed`, MIT, `source_updated_at` 2026-12-22T21:11:46Z, `indexed_at` 2026-12-23T03:33:38Z) in all three modes; `combine keyword matching and semantic similarity in one query` → OpenSearch *Vector search concepts › Search techniques* / *Combining multiple search techniques* with `lexical_rank`/`vector_rank` shown (hybrid fused 0.0325 each). `/readyz`: `bm25`, `vector`, `hybrid` ok, "1306 of 1306 active documents have a vector". `/v1/public/sources` lists both pinned snapshots (763 and 442 sections) next to the issues (`local_only_unreviewed`). Server log contained no query text. Process stopped afterwards; port 8000 closed.
* Genuine-corpus integration test (real model + real pinned text read offline from the snapshot cache + real PostgreSQL/OpenSearch, 13 pages): all three modes return pinned-commit blob URLs, `licensed_reviewed`, snapshot-time `source_updated_at`; paraphrase "send a big file back to the client in pieces" finds the streaming/response pages in vector and hybrid top-3.

## Tests and checks

| Command | Result (2026-12-22/23) |
|---|---|
| `uv lock --check` | passes (59 packages; 13 added for onnxruntime/tokenizers/numpy and their dependencies) |
| `uv run ruff check src tests` / `ruff format --check src tests` | pass / 66 files formatted |
| `uv run mypy` (strict) | no issues, 35 source files |
| `uv run pytest` | **346 passed** (Phase 1 had 208) |
| `scripts/test-integration.sh` | **100 passed** (Phase 1 had 52), real PostgreSQL 16.16 + OpenSearch 2.19.9, dedicated `contextforge_test` and `cf-test-*` indexes |

New unit coverage: RRF (exact formula, ties, order independence by property test, bounds), collapse, metrics against hand-computed values, bootstrap determinism/CI behaviour, dataset validation and the freeze gate (any drift refuses held-out), markdown extraction (both dialects, code fences, anchors, splitting, redaction, caps), git connector against a real local repo (selection, symlink/exec/traversal/non-UTF-8/size/count bounds, licence-blob refusal, no-network-without-flag, argv/env safety), embedding spec/fingerprint/validation/download hash discipline, retrieval service orchestration, vector query/scope/model-mismatch/fail-closed behaviour, API modes/degradation/forged scope/log hygiene. Integration coverage is listed in the README. Fixtures remain labelled synthetic and the only deterministic embedder lives under `tests/` and carries a key no real index can match.

## Defects found and fixed during this phase

* `RecordStore.set_projection` had an untyped SQL parameter (`IndeterminateDatatype`); found by the real rollback drill *after* the alias had moved (the swap is idempotent, so re-running recovered); fixed, regression test added.
* `embed run --max-records` could overshoot within a batch; found by an integration test; fixed (hard cap).
* `/readyz` vector coverage counted restricted/tombstoned documents (a non-public existence leak through a public endpoint); restricted to the public scope; test asserts the exact count.
* After a rollback a process configured for v3 would have labelled v2 hits as v3; hits from another physical index now fail closed.
* The generation validator ignored the engine's own `_version` (and the scan did not request it); both fixed.
* Heading cleaning stripped underscores (`response_model` → `responsemodel`); fixed before any data was ingested.
* An escaped-newline typo would have written one-line artifacts; the latency protocol had a first-arm penalty; the readiness text named the configured instead of the loaded model. All fixed.
* Real-engine behaviours worth knowing (now tested): partial updates bump `_version`, so tampered documents read as inconsistent metadata; a deleted document keeps its external-version tombstone for `index.gc_deletes` (60 s), so the same version cannot be re-created in that window.

## Known limitations and blockers

* Judgments are AI-assisted, single-annotator, pooled from the evaluated systems (so `judged@10 = 1.0` by construction) and small (29–31 answerable queries per split): **Codex should audit a sample of `qrels.jsonl` before any strong claim**. The held-out judgments were pooled from the same frozen systems before the freeze, which is standard but means the split is not independent of the systems in the way a separately labelled set would be.
* The semantic arm is a 33M-parameter general model: it blurs exact strings, prefers overview pages on self-similar documentation, and 4.9% of documentation sections (and 56% of issues) exceed its 512-token input and are embedded from their first 512 tokens. No cross-encoder reranker was built (optional; deferred).
* Equal-weight RRF only; no server-side fusion arm; no abstention.
* `source_updated_at` for documentation is the snapshot commit time, an upper bound on the last change, not a per-file modification time (would need history).
* Documentation text is cached locally; its publication is not approved by this phase. Issues remain `local_only_unreviewed`.
* Projection and embedding are manual batch jobs (no outbox/worker/freshness SLO, Phase 3); no authentication, per-request authority verification or ACL evaluation (Phase 4); single-node, security-disabled OpenSearch bound to loopback; no concurrency/load or failure-recovery measurement (Phase 6); free-tier memory feasibility is only indicated by the measured 299 MB API footprint (model loaded) and 1.13 GB peak of the embedding job, not tested on any hosted runtime.
* The GitHub Actions workflow still has never run, and it does not run the integration or model-dependent tests.

## Remaining work and hand-off

1. Codex: re-run `scripts/dev-up.sh && scripts/test-integration.sh` (needs the cached model and snapshots; first-time commands are in the README), audit a sample of `eval/qrels.jsonl`, and re-run `contextforge eval run --split heldout` if desired (it refuses if inputs drifted).
2. Decisions for the owner: whether to commit Phase 2 (nothing is committed), whether to authorise a licence-verified public benchmark and which dataset, and whether to invest in a reranker or weighted fusion given the measured ceiling on this corpus.
3. The dev stack was left running with alias `contextforge-records` → `contextforge-records-v3` (v2 kept as the rollback index). Stop it with `docker compose down` (add `-v` to delete data).
