# Ranking evaluation set (Phase 2)

Frozen, license-safe inputs for comparing BM25, vector (k-NN) and hybrid (RRF) retrieval over the
genuine documentation corpus. **Only query text, document IDs, grades and hashes are stored here**:
no upstream document text, so nothing here needs a licence. Run artifacts contain IDs, ranks,
scores and timings only.

| File | Content |
|---|---|
| `queries.jsonl` | 66 queries: id, `dev`/`heldout` split, type, text, `answerable`, `authored_from` (documents the author read) |
| `qrels.jsonl` | 1,187 judgments `{query_id, doc_id, grade, basis, pooled}`; grades 0/1/2 |
| `FROZEN.json` | SHA-256 of both files, corpus fingerprints, model key and retrieval configuration, written **before** the held-out run |
| `manifests/*.manifest.json` | per-source corpus manifest: pinned commit, license blob SHAs and evidence, every document path + blob SHA + section count, skip counts, corpus fingerprint |
| `runs/<run-id>/` | `summary.json` (aggregates, paired statistics, latency, environment), `per_query.jsonl`, `failures.md` |

## Evaluation unit and corpus

* **Unit = document** (`parent_id` = `doc:<repo>:<path>`, independent of the commit). Sections are
  the indexed/retrieved passages; every arm ranks sections and the *same* function
  (`retrieval.fusion.collapse_to_parents`) keeps the best-ranked section per document, so no
  retriever is judged at a different granularity. Candidate depth is 100 sections per arm.
* **Eligible corpus**: all `doc_section` records (1,205 sections of 162 pages, from the pinned
  FastAPI and OpenSearch documentation snapshots). GitHub issues stay in the index but are excluded
  from evaluation by a `source_type=doc_section` filter that every arm applies identically (their
  publication rights are unreviewed, and they carry no judgments).
* Fingerprints: see `FROZEN.json`; they come from the manifests and are verified before a held-out run.

## Queries

66 queries written from the corpus inventory (page titles and headings) **before any retrieval
output was seen**: 13 exact identifiers, 7 error messages (verified to occur in the corpus by
grep), 18 paraphrases that avoid the page's own terms, 14 "how do I" questions, 8 queries whose
vocabulary overlaps the *other* source (the intended sense is unambiguous), and 6 no-answer queries
about topics absent from the corpus. The split (34 dev / 32 held-out, 31/29 answerable) was drawn
with a fixed-seed shuffle (`20261222`) inside each query type.

## Relevance scale and annotation process

* **2** the page directly answers the query. **1** the page covers a closely related aspect or
  supporting material a reader would open next. **0** not relevant (including pages that only share
  keywords in a different sense). Unjudged documents count as 0.
* **Who:** one AI annotator (Claude Sonnet 5.5, this project's implementation agent). **No human
  annotator and no inter-annotator agreement.** The judgments are *AI-assisted, single-annotator,
  not independently human-verified*. Codex (the owner's reviewer) is asked to audit a sample before
  any strong claim is made from them.
* **How:** judgments were *pooled*: the union of the top-10 documents of every arm (BM25, vector,
  hybrid and the dev-only identifier experiment) was shown as page title › section heading; the
  annotator wrote a grade for every relevant document and every unlisted pooled document is
  recorded as grade 0. Documents the author read to write the query (`authored_from`) were read in
  full; pooled documents were judged from title/heading (and, when ambiguous, a short excerpt or a
  literal-term lookup in the database). The `basis` field says which. Nine relevant documents were
  retrieved by *no* arm in its top 10 and were added by the annotator (`pooled: false`); they show
  up as genuine misses.
* **Pooling consequences (stated, not hidden):** `judged@10` is 1.0 for every arm *by construction*,
  because the arms that were pooled are the arms that are evaluated. A new system, or the same
  system with a different `k`/depth, retrieves some unjudged documents that would score as
  non-relevant (see the `judged@10` column of the dev sensitivity runs). Pooling from the arms
  under test slightly favours them against a hypothetical outsider.
* **Incomplete judgments:** 150 relevant judgments (72 grade 2, 78 grade 1), mean 2.5 relevant
  documents per answerable query. Relevant documents that nobody retrieved are only known if the
  annotator thought of them, so recall is an *optimistic* estimate.
* **Kubernetes caveat:** `q061` (kubernetes horizontal pod autoscaler) is a no-answer query because no
  page explains HPA configuration, although FastAPI's Docker/deployment pages mention Kubernetes in
  passing.

## Metrics (definitions in `src/contextforge/evaluation/metrics.py`)

nDCG@10 (graded, linear gain, `log2(rank+1)` discount, ideal ranking from all judged grades),
Recall@10 and MRR@10 (binary: grade >= 1). A query with no relevant document has *undefined*
relevance metrics: it is excluded from the averages (not counted as 0 or 1) and analysed
separately (top-1 score per arm; the system has no abstention mechanism). Paired per-query deltas
with a percentile bootstrap (10,000 resamples of queries, seed `20261222`, 95% interval) compare
arms on identical queries. With 29-31 answerable queries per split the intervals are wide.

## Protocol and freeze

1. Retrieval configuration was fixed *a priori* (RRF `k=60`, the original paper's value; depth 100;
   the pinned model). Only the dev split was used to look at sensitivity (`k` in 10..200, depth in
   20/50/100); a different `k` would have been adopted only if it improved dev nDCG@10 by >= 0.02. It
   did not (range 0.841-0.848), so nothing was tuned.
2. `contextforge eval freeze` wrote `FROZEN.json`. `eval run --split heldout` refuses to run unless
   queries, judgments, corpus fingerprints, model and configuration still match it.
3. The held-out split was run **once** (`runs/heldout-final`). The held-out *judgments* were pooled
   from the same frozen systems before the freeze (standard for pooled qrels); no parameter was
   chosen from any held-out result.
4. `bm25_ident` (identifier-aware analysis of `title.ident`/`content.ident`) is a **separately named
   dev-only experiment**; the original BM25 arm is unchanged and is the baseline.

## Supplemental corpus identity (added after the original held-out run)

`FROZEN.json` pins the *sources* (manifest fingerprints taken from a sync checkpoint) and the query/judgment files; it does not prove which sections were actually retrieved. **`FROZEN.supplement-1.json`** (captured 2026-12-23, *after* the original held-out run and after Codex's independent revalidation, and labelled as such inside the file) adds the missing proof: an *authority fingerprint* (every eligible public documentation record: ID, source, parent document, `version_seq`, content hash, and the embedding input fingerprint recomputed from the text) and an *index fingerprint* read back from the live index (version, engine version, hash, embedding model and fingerprint), plus actual cluster topology. `eval run` now refuses to run if the corpus is inconsistent (authority vs index vs embedding cache), differs from the supplement, or changes while the run is in progress. The original `FROZEN.json`, queries, qrels and `heldout-final` artifacts are byte-identical; `heldout-supplement-1-repro` and `heldout-phase3-recheck` reproduce all 96 ranked lists and every metric exactly (`contextforge eval compare`). If the live corpus later changes, reproduce the evaluation in an isolated profile (a separate database and alias populated from the pinned manifests) instead of overwriting a freeze: the authority fingerprint is reproducible from the pinned snapshots alone.

## Shared index and the isolated-profile protocol (added in Phase 4)

BM25 statistics are shard-wide, so documents of *other* corpora that share the serving index (the opt-in synthetic sandbox) shift scores slightly and can reorder near-ties deep in a public ranking even though every filter excludes them. Observed on the dev stack after seeding 12 synthetic documents: all 96 metric sets and every aggregate reproduced, **90/96 rankings were identical**; the 6 differences were at ranks 5-9 (one set difference at rank 8 of a BM25 list). `eval run --split heldout` therefore **refuses a shared index** (it counts non-public documents in the alias) unless `--allow-shared-index` is given, and records `shared_index`/`index_non_public_docs` in the run summary.

The reproducible protocol is `uv run python scripts/eval_isolated.py`: it mirrors exactly the genuine public records (and their cached embeddings) from PostgreSQL into a separate alias on the same cluster, runs the held-out evaluation through the normal corpus-identity gate and compares it with `heldout-final`, then deletes the mirror. Observed: aggregates equal, all BM25 rankings identical, 94/96 rankings identical - the two differences are the *approximate* vector and hybrid rankings of `q066`, a no-answer query (no relevance metrics). A rebuilt HNSW graph is not guaranteed to return an identical approximate ranking; only the *same physical index* reproduced 96/96 (Phase 3). `heldout-final` is unchanged; `heldout-phase4-shared-index` and `heldout-phase4-isolated` are additional, labelled runs.

## Reproduce

```bash
scripts/dev-up.sh
uv run contextforge model fetch --download            # pinned weights, SHA-256 verified
uv run contextforge ingest git-docs --download        # pinned commits, read-only git
uv run contextforge embed run && uv run contextforge index rebuild --publish
uv run contextforge eval run --split dev     --arms bm25,vector,hybrid --run-id dev-final
uv run contextforge eval run --split heldout --arms bm25,vector,hybrid --run-id heldout-final
python scripts/eval_failures.py eval/runs/heldout-final
```

To regenerate judgments from scratch: `uv run contextforge eval pool` writes the pool sheet to the
git-ignored `data/local/eval/` (it contains excerpts and must not be committed).
