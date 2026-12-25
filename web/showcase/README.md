# Snapshot-search showcase (static)

A separate Vite + React entry point in the existing web tree. It is **not** the Next.js workspace in `../src`: it has no server routes, no API, no secrets and no backend, and it reuses the Phase 5 design system (`../src/app/globals.css`, icons).

* **What it does:** every query is analysed and ranked with BM25F in the browser (in a Web Worker) over a versioned snapshot of FastAPI and OpenSearch documentation; per-result score breakdown ("Inspect ranking"), provenance links, source/section filters, light/dark, keyboard and mobile support, an Evidence page and a Notices page.
* **What it does not do:** semantic/hybrid ranking, the Context API, tenants, authority verification, live upstream data. It says so in the UI.
* **Fail-closed:** the page downloads `data/manifest.json`, then each file named in it; each file's size and SHA-256 are verified and its schema validated before use. Any missing, truncated, tampered or malformed file shows an error and **no results**; nothing else is substituted.

## Layout

| Path | Role |
|---|---|
| `src/engine/analyzer.ts`, `porter.ts` | one analyzer used by both the index builder and live queries (identifier-aware tokens, Lucene English stop words, Porter stemming) |
| `src/engine/bm25.ts` | BM25F ranking, filters, paging, per-term `explain()` (parameters fixed a priori: k1 1.2, b 0.75, title weight 2) |
| `src/engine/artifact.ts` | the snapshot schema, strict validators, SHA-256 helper |
| `src/engine/core.ts`, `worker.ts`, `client.ts` | download/verify/index/search core; Web Worker host; client (labelled in-process fallback if Workers are unavailable) |
| `src/builder/build.ts` | build + independent review of the artifact (Node only, never shipped) |
| `src/ui/*`, `App.tsx` | the interface |
| `scripts/build-data.mjs` | export → versioned data; re-reads and reviews what it wrote |
| `scripts/serve.mjs` | plain static file server used to test the production build |
| `scripts/rank-queries.mjs` | rank evaluation queries with the same engine (dev split only) |
| `tests/` | Engine, artifact/loader failure paths and component tests over a SYNTHETIC fixture |
| `public/data/` | **generated, git-ignored** documentation data; never edit by hand |

## Commands (Node 22)

```bash
# 1. export, evaluate, build, review and hash EVERYTHING (from the repository root):
.venv/bin/python scripts/phase7_bundle.py            # -> data/local/publication/{bundle,BUNDLE.json}

# 2. day-to-day
cd web
npm run showcase:build        # vite production build (needs showcase/public/data from step 1)
npm run showcase:preview      # serves showcase/dist at http://127.0.0.1:4173/contextforge-demo/
CONTEXTFORGE_SHOWCASE_RUN=phase8-review npm run smoke:showcase # real-Chrome gate; preserves Phase 7/8 measurements
npm run check                 # lint + typecheck (both projects) + all tests + both builds
```

Index and snapshot formats, the refresh procedure and publication rules: `docs/SNAPSHOT_REFRESH.md`, `docs/PUBLICATION_PACKET.md`, `deploy/static/README.md`.
