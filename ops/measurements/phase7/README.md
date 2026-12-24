# Phase 7 measurements

All numbers were measured on one machine (Apple M3 Pro, 12 CPUs, 18 GB, macOS, Chrome 159 headless via Playwright); one run per number unless stated. None of them describes a network, another device, or a hosted service.

| File | What | How to reproduce |
|---|---|---|
| `browser-bm25-dev.json` | browser BM25F on the **dev** split of the frozen evaluation (31 answerable queries): nDCG@10 0.7928, Recall@10 0.8742, MRR@10 0.8505, judged@10 0.7839; paired difference vs the recorded OpenSearch BM25 arm +0.0391, 95% interval [−0.0389, +0.1287] (includes zero) | `scripts/phase7_bundle.py` (re-runs it) or `web/showcase/scripts/rank-queries.mjs` + `scripts/phase7_eval_browser.py` |
| `showcase-browser.json` | production build in real Chrome: wire bytes (12 requests, 604,491 B incl. headers), load times, 48 timed queries (worker and 4×-throttled main thread), JS heap | `cd web && npm run showcase:build && npm run smoke:showcase` |
| `runtime-footprint.json` | the real API (public profile): cold start to ready 1.5 s, RSS 200–300 MB (macOS), model file 133 MB, OpenSearch container 870 MiB of 1 GiB | `scripts/phase7_runtime_footprint.py` (starts and stops only the `cfx6` experiment containers) |

Caveats that apply to all of them: the held-out evaluation split is one-shot and was **not** used; judgments are AI-assisted, single-annotator, pooled from the OpenSearch arms (so a new engine is penalised for unjudged hits); the browser numbers are loopback timings without network latency; no figure here is an availability, scale or production-readiness claim.
