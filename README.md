<h1 align="center">ContextForge</h1>

<p align="center"><b>Search that shows its work: find engineering knowledge, see why it ranked, and trace it to the source.</b></p>

<p align="center"><a href="https://ankita2525.github.io/contextforge-demo/"><b>Try the live demo &rarr;</b></a><br/><sub>No login. Runs in your browser over real FastAPI and OpenSearch documentation.</sub></p>

<p align="center"><img src="https://raw.githubusercontent.com/Ankita2525/ContextForge/2bc4086a42aebb942e80dc2715051812ee94674b/docs/assets/contextforge-search.png" width="760" alt="ContextForge home page: a search box, and three example questions with the real top results, highlighted terms and links to the source on GitHub."/><br/><sub>The public demo. The example results come from a real search in the browser, not from a script.</sub></p>

## Product demo (89 seconds)

[![Watch the ContextForge product demo](https://raw.githubusercontent.com/Ankita2525/ContextForge/2bc4086a42aebb942e80dc2715051812ee94674b/docs/assets/contextforge-video-thumbnail.jpg)](https://github.com/Ankita2525/ContextForge/releases/tag/v1.0.0)

[Watch or download the video and captions](https://github.com/Ankita2525/ContextForge/releases/tag/v1.0.0). Narration is AI-generated; the video distinguishes the public snapshot from the full local system.

## The problem

Engineering knowledge sits in documentation, issue trackers and internal sources. Finding a relevant passage is only half the job. A person, or an AI assistant, also needs to know where it came from, whether it is current, and whether they are allowed to see it.

ContextForge is the **retrieval layer** underneath those applications. It is not a chatbot: it does not write answers. The full system finds evidence, checks it against the source of truth, and returns it with citations that a chatbot, a coding assistant or a person can rely on.

## What it does

- **Finds the right passages.** Keyword (BM25), semantic (local embeddings) and hybrid ranking, scored against a frozen set of test queries.
- **Explains keyword ranking.** The public demo's ranking inspector shows per-term BM25F contributions.
- **Stays consistent.** PostgreSQL holds the versioned truth. A transactional outbox and worker keep the search index in sync, and the index can always be rebuilt.
- **Verifies before it answers.** Each candidate is re-checked for current version and access. If that check cannot run, it returns nothing rather than guess.
- **Serves AI applications.** A Context API returns cited evidence within a token budget.

<p align="center"><img src="https://raw.githubusercontent.com/Ankita2525/ContextForge/2bc4086a42aebb942e80dc2715051812ee94674b/docs/assets/contextforge-ranking-inspector.png" width="760" alt="Search results for 'background tasks' beside the ranking inspector, which shows the BM25F score, query analysis, per-term score breakdown and provenance for the top result."/><br/><sub>Results with the ranking inspector open, including the per-term score breakdown. FastAPI documentation excerpts, MIT licence, with source links.</sub></p>

## Architecture

<p align="center"><img src="https://raw.githubusercontent.com/Ankita2525/ContextForge/2bc4086a42aebb942e80dc2715051812ee94674b/docs/assets/contextforge-architecture.svg" width="860" alt="Architecture diagram. Full local stack, sync: sources feed PostgreSQL, then an outbox and worker, then OpenSearch. Full local stack, query: client, FastAPI, candidate retrieval from OpenSearch, an authority check against PostgreSQL that fails closed, then verified results. Public demo: snapshot files, a browser Web Worker running keyword ranking, ranked results."/></p>

1. **Sync.** Pinned sources are written to PostgreSQL. An outbox and a worker project each change into OpenSearch, with retries, deletes and reconciliation.
2. **Query.** FastAPI gets candidates from OpenSearch, then PostgreSQL confirms each one is current and permitted. Only verified, source-linked results leave the system.
3. **Public demo.** The website searches a fixed snapshot of 1,198 real documentation sections in the browser. It does not run hybrid search, live ingestion, permission verification or a hosted backend.

## What the evidence shows

| Measurement | Result |
| --- | --- |
| Public demo ranking, 31 development queries | nDCG@10 **0.793** against 0.754 for OpenSearch BM25. The interval includes zero, so no difference is established. |
| Full system, 29 held-out queries | BM25 0.749, vector 0.736, hybrid 0.773. The hybrid-versus-keyword confidence interval includes zero. |
| Primary OpenSearch node killed (3 nodes) | 5,039 of 5,039 requests succeeded. |
| Authority database offline for 10 seconds | 831 requests failed closed and none returned unverified results. |
| Hybrid search, 16 clients | 52.5 requests/s on one node, 46.9 on three. The cluster was not faster. |

The corpus is small (1,198 sections from 160 genuine pages in the public snapshot) and every experiment ran on **one machine**. These are controlled tests, not a production SLA, an availability figure or a scale claim. Relevance judgments are AI-assisted and from a single annotator. The development-split figures were also used for sensitivity checks; the held-out split was evaluated once. Details: [evaluation protocol](eval/README.md), [case study](docs/CASE_STUDY.md), [distributed experiments](docs/PHASE_06_REPORT.md).

**Tests.** Phase 7 backend: 722 unit and 381 integration tests against real PostgreSQL and OpenSearch. Phase 8 frontend: 370 tests, and 99 of 99 real-Chrome checks of the public demo on the revised build (the earlier 95 plus four inspector-table fit checks, which now also fail on a header word broken across lines). Independent review repeated the 722 backend unit tests and the 370 frontend tests; the integration count and the real-Chrome run are recorded results from the implementing run, because the reviewer's sandbox could not launch Chrome. See the [Phase 7 report](docs/PHASE_07_REPORT.md).

<details>
<summary>Evidence page of the demo</summary>
<p align="center"><img src="https://raw.githubusercontent.com/Ankita2525/ContextForge/2bc4086a42aebb942e80dc2715051812ee94674b/docs/assets/contextforge-evidence.png" width="760" alt="The Evidence page: four plain-language findings, each with its figure and a link to the details."/><br/><sub>The demo states each finding together with its limits.</sub></p>
</details>

## Technology

- **Backend:** Python 3.11, FastAPI, PostgreSQL, OpenSearch, BGE-small embeddings (ONNX, run locally)
- **Frontend:** React, TypeScript, Next.js (local workspace), Vite (public demo)
- **Engineering:** Docker Compose, pytest, Vitest, Playwright

No paid API, hosted service or model API is needed to run any of it.

## Run it locally

Requirements: Docker Compose, Python 3.11, [uv](https://docs.astral.sh/uv/), Node 22.

```bash
scripts/dev-up.sh
uv run contextforge model fetch --download
uv run contextforge ingest git-docs --download --manifest-dir eval/manifests
uv run contextforge embed run
uv run contextforge index rebuild --publish
uv run contextforge search "stream a large response" --mode hybrid --unit document
scripts/web-up.sh
```

The workspace opens at `http://127.0.0.1:3000`; stop it with `scripts/web-down.sh`. Services listen on loopback only and are not meant to be exposed. Setup, commands and tests: [engineering guide](docs/ENGINEERING_GUIDE.md) and [web guide](web/README.md).

## Learn more

[Engineering guide](docs/ENGINEERING_GUIDE.md) · [Case study](docs/CASE_STUDY.md) · [Architecture decisions](docs/ARCHITECTURE_DECISIONS.md) · [Security invariants](docs/INVARIANTS.md) · [Evaluation](eval/README.md) · [Public demo code](web/showcase/README.md) · [Release record](docs/PUBLIC_RELEASE.md)

Project code is under the [MIT licence](LICENSE). The demo searches documentation from the FastAPI (MIT) and OpenSearch (Apache-2.0) projects, which remain theirs; see the [notices](https://ankita2525.github.io/contextforge-demo/#/notices). ContextForge is not affiliated with either project.
