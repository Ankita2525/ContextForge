# Phase 7 report: deployment preparation (static showcase candidate, publication gate, hosting study)

Status: **implemented locally; independent review and revised release recorded in `PHASE_07_REVIEW.md`; final Chrome rerun on the revised release passed 67/67 (section 11); local implementation accepted in `PHASE_07_CLOSURE.md`; publication awaits owner approval.** Nothing was published, pushed, deployed or sent anywhere; no account, service or payment was created; no public URL exists. Phase 7 work is **uncommitted** (HEAD `fda4c3b`, the local Phase 6 baseline commit the owner authorized at the start of this phase). Dates: 2026-12-23/24.

## 1. Verdict in four lines

1. **Static Snapshot-search site: built, reviewed and verified locally** in real Chrome from a production build served by a plain static file server; it is the recommended public experience. It is *not* published and must not be until the owner approves `docs/PUBLICATION_PACKET.md`.
2. **Hosted live backend at zero cost: not established; not recommended.** The only free OpenSearch states "No security plugin", and three independent idle-suspension behaviours sit in the request path. No deployment config for it is shipped.
3. **Rights:** the publication gate proposes 1,198 sections of 160 pages; 7 sections are withheld for owner review (vendor promotion, one third-party quotation). Licence texts were verified against the pinned upstream blobs. Open items for the owner are listed in the packet (§7, §8).
4. All earlier functionality, the genuine dev corpus and the frozen evaluation are intact (hashes unchanged, 1,318/1,318 reconciled clean, 164/164 and 57/57 live browser checks).

## 2. Phase 6 baseline commit (authorized)

After the required checks, one local commit: **`fda4c3b`** "Phase 6 baseline: public-candidate profile, distributed experiments, review corrections" (65 files; trailer `Co-Authored-By: Claude Sonnet 5.5`). Checks before staging: 66 candidate paths listed and scanned for forbidden names/types, credential shapes, the owner's e-mail, and the *values* of the experiment/dev passwords (none found); ruff, format, strict mypy and 655 unit tests passed on the exact tree; the staged set equalled the scanned set; `docs/PHASE_07_PROMPT.md` was deliberately left out. Not pushed.

## 3. What was built

| Area | Deliverable |
|---|---|
| Publication gate | `src/contextforge/publication.py`, `publication_evidence.py`, CLI `contextforge publication export|verify`, `publication/notices/` (committed upstream licence/NOTICE texts re-hashed against pinned blobs, plus the bundled-software MIT notice), `publication/inventory/` (path-level inventory of all 162 documents) |
| Static site | `web/showcase/` (Vite + React): analyzer, Porter stemmer, BM25F engine, Web Worker host, strict artifact validators, UI (search, ranking inspector, filters, Evidence, Notices, light/dark), shared Phase 5 design system |
| Build and review | `scripts/phase7_bundle.py` (export → evaluate → build → independent review → scan → hash), `web/showcase/scripts/*`, `deploy/static/verify_bundle.py` |
| Deployment preparation | `deploy/static/README.md` (runbook), inert example Pages workflow, `docs/DEPLOYMENT_OPTIONS.md`, `docs/SNAPSHOT_REFRESH.md`, `docs/PUBLICATION_PACKET.md` |
| Portfolio | `README.md` (two usage paths), `docs/CASE_STUDY.md`, this report, `docs/ARCHITECTURE_DECISIONS.md` (Phase 7 block) |
| Tests | 71 new Python tests (67 unit incl. 4 added in review, 4 integration), 147 new web tests (incl. 1 added in review), a 67-check real-browser gate |

Existing files modified (10): `.gitignore`, `README.md`, `docs/ARCHITECTURE_DECISIONS.md`, `docs/IMPLEMENTATION_PLAN.md`, `src/contextforge/cli.py` (new `publication` command group; no existing behaviour changed), `web/eslint.config.mjs` (ignore generated showcase output), `web/package.json` + `package-lock.json` (scripts; `vite@8.4.5` pinned as a direct dev dependency: it was already installed transitively, no version changed), `web/tsconfig.json` (`showcase` excluded; it has its own), `web/vitest.config.mts` (also collects `showcase/tests`).

## 4. How it works (and what it deliberately is not)

* **Data path:** authority (PostgreSQL, read in one read-only REPEATABLE READ snapshot, tombstoned records excluded) → eligibility predicate → owner-review holds → deterministic export with fingerprint over id + authority hash + **exported text** → TypeScript builds the versioned artifact (`manifest.json`, docs, inverted index, evidence, NOTICES; content-hashed names).
* **Query path (all in the browser):** the *same* analyzer used at build time analyses the query (identifier-aware tokens, Lucene English stop words, Porter stems); BM25F over the postings (k1 1.2, b 0.75, title weight 2, fixed before any measurement); filters never change scores; ties by section order; snippet and per-term breakdown computed on demand. Runs in a Web Worker; a labelled main-thread fallback exists if Workers are unavailable.
* **Fail-closed:** each file's size and SHA-256 are verified and its schema validated before use; any missing, truncated, tampered or malformed file, or a context without WebCrypto, shows an error and **no results**; the engine is left unloaded; nothing else is substituted.
* **Labelling:** "Snapshot search · snapshot-v1-f0a207f6d27a", sources with commits and times, index build time and corpus scope on every page; the UI says there is no database, permission check or live service and that semantic/hybrid exist only in the full local stack.
* **Not done on purpose:** semantic/hybrid in the browser (a 133 MB model plus runtime for a fallback that must stay small; approximating it would be undisclosed substitution), any fake Context API/tenant/authority/service-health display.

## 5. Verification (commands and results)

| Check | Command | Result |
|---|---|---|
| Backend lint/format/types/lock | `ruff check src tests`; `ruff format --check src tests`; `mypy src`; `uv lock --check` | clean; 118 files formatted; 57 source files, no issues; lock unchanged |
| Unit tests | `pytest tests/unit` | **722 passed** (655 before this phase; 718 at first hand-off, +4 added in review) |
| Integration (real PostgreSQL + OpenSearch + model) | `scripts/test-integration.sh` | **381 passed** (377 before: +4 publication); disposable `contextforge_test` only; rerun on the revised tree after Codex's edits (section 11) |
| Web | `cd web && npm run check` (lint, both typechecks, tests, Next build, showcase build) | **354 tests passed** (207 existing + 147 new; 353 at first hand-off); `npm audit --omit=dev`: 0 vulnerabilities |
| Dev live browser smoke | `scripts/web-up.sh --sandbox` + `npm run smoke` | **164/164** (unchanged app) |
| Public-profile live smoke | `scripts/public-profile.sh up single` + `npm run smoke:public` | **57/57** |
| Static production gate | `npm run showcase:build && npm run smoke:showcase` | **67/67** (details below) |
| Dev corpus / frozen evidence | `reconcile --no-repair`; `eval identity`; `shasum` | 1,318/1,318 clean; identity `8576c97d…`/`5f3c4ca0…` (1,205 eligible); FROZEN `e024f080…`, qrels `a17a0804…`, queries `742fd8e4…`, supplement `3aa545ab…` unchanged; `git status eval/` empty |

**Mutation checks** (each protection disabled, a test must fail; all restored byte for byte): web, 7/7 killed (skip hash check, skip size check, skip URL validation, link guard off, filter ignored, stale data kept after failed reload, order-dependent scoring); Python publication gate, 8/8 killed after adding one missing test (the first run left one survivor: the ID-collision guard had no test) (holds ignored, eligibility ignored, no length bound, fingerprint ignoring text, licence blob unchecked, forbidden-content scan skipped, ID collision unchecked, manifest cross-check skipped).

**The browser gate (67 checks; real Chrome 159, production build under a sub-path from `serve.mjs`):** every request is recorded and any non-static origin is aborted and counted (0 attempted); 14 varied arbitrary queries (not the example chips) match an independent Node run of the engine in ranking and score, and an expected page is in the top 3 for each query with an expectation (e.g. "gzip middleware" → `advanced/middleware.md`, "CORS" → `tutorial/cors.md`, "multi_match best_fields tie_breaker" → the OpenSearch multi-match page); highlight terms are genuine; no-result, stop-word-only, hostile query text and a 2,000-character query; source/section filters equal the independent filtered run; ranking is deterministic across reloads; every link is a pinned GitHub file URL with noopener/noreferrer/nofollow; the inspector's per-term contributions sum to the card score; "Show more" and the 50-result cap; `/`, Escape and tab order; light, dark and system themes; 1280/768/390/320 px with no horizontal overflow and a DOM audit (heading order, landmarks, names, target size, contrast of every text run); six corrupted or missing data variants (missing index, missing manifest, tampered docs, truncated index, tampered manifest hash, garbage evidence) all fail closed and "Try again" recovers once the file is restored; no Worker → labelled main-thread engine returns the same ranking; no API/web backend listening (8000/3000/8100) while the page searches. Screenshots are kept in the git-ignored `data/local/screens/phase7/` (they contain real excerpts).

### Measurements (this Mac: Apple M3 Pro, 18 GB; Chrome headless; loopback; one run per number)

| Quantity | Value | Source |
|---|---|---|
| Artifact | 1,198 sections · 160 pages · 4,893 terms · 66,302 postings; 11 files, 2,402,431 B (revised release) | `BUNDLE.json` |
| First visit on the wire (gzip) | 12 requests, 604,514 B incl. headers (docs 329 KB, index 174 KB, app JS 84 KB) | `showcase-browser.json` |
| Cold first visit → results ready | ≈ 236 ms wall in the final run (≈ 180–240 ms across runs; engine download+verify+build reported by the page ≈ 66 ms); warm reload ≈ 118 ms | same (loopback, no network latency) |
| Query ranking time | median 1.8 ms, p95 2.4 ms over 48 queries; round trip via the worker median 11 ms | same |
| Engine on a main thread throttled 4× | ranking median 8.1 ms (p95 10.4 ms), round trip median 8 ms | same (Chrome's throttle does not slow a Worker, so the pessimistic case runs the engine on the main thread) |
| JS heap (engine in-process) | ≈ 7.3 MB | same |
| Quality, **dev split only** (31 answerable queries) | nDCG@10 **0.7928**, Recall@10 0.8742, MRR@10 0.8505, judged@10 0.7839; OpenSearch BM25 arm on the same queries 0.7537; difference +0.0391, 95% bootstrap interval [−0.0389, +0.1287] (**includes zero: no difference established**) | `browser-bm25-dev.json` |

Caveats: judgments were pooled from the OpenSearch arms, so 21.6% of this engine's top-10 documents are unjudged and score as non-relevant (the figure is conservative, not evidence of superiority); one AI annotator; 31 queries; the held-out split is one-shot and was **not** used; no network, device or CDN effects were measured.

## 6. Hosting study (primary sources read 2026-12-23; `docs/DEPLOYMENT_OPTIONS.md`)

* **Static: recommended.** GitHub Pages: free on public repositories only; site ≤ 1 GB; soft 100 GB/month; not for commercial use. Cloudflare Pages: 20,000 files / 25 MiB per file / 500 builds per month on Free; Cloudflare now points new static sites at Workers (not evaluated). The site is 2.4 MB.
* **Live backend: not recommended.** Render free web service: 512 MB, 15-minute idle spin-down (~1 min start), 750 instance-hours, free Postgres expires after 30 days with no backups. Neon free: 100 CU-hours, 1 GB, scale-to-zero after 5 min (cannot be disabled). Aiven free OpenSearch: one per organization, fixed region, no SLA, idle shutdown needing a console restart, **"No security plugin"**: least-privilege separation could not be established and the project's rule is not to weaken safeguards. Measured: the real API is 200–300 MB resident (macOS accounting) and OpenSearch used 870 MiB of 1 GiB, so a 512 MB host cannot hold the index. Region availability for a new account, Neon wake latency and Linux resident size were **not** measured.

## 7. Issues found and fixed during the phase (kept visible)

* The first export check showed that tampering with section text left the fingerprint unchanged; the fingerprint now binds the exported text.
* A scan of published sections found a third-party quotation (an unnamed user) and sponsor/vendor promotion; both are held, not silently published. A check for software licences found React bundled without its MIT notice; it is now in NOTICES with versions verified against the lockfile.
* The hygiene scanner was too strict at first; each finding was triaged (vendor React strings, documentation text about passwords or `127.0.0.1`, an escaped-JSON false positive) and handled by explicit per-file-class rules, not by loosening a global pattern; 13 planted-violation tests prove it still catches each class. The scanner reads the owner's identity from git config at runtime (nothing identifying is written into the repository).
* Rebuild determinism failed once because a provenance-hashed result file contained Node timings; timings were removed from it. Three rebuilds with one timestamp are now byte-identical.
* The accessibility audit found heading-order jumps and block-level `<b>` in the Evidence flow; fixed in the markup. A dark-mode contrast reading was a transition-timing artefact of the audit, fixed in the audit, not the app.
* `web/showcase/src/build/` was silently git-ignored by an existing generic `build/` rule; the directory was renamed so the builder source is tracked.

## 8. Known limitations and what is not verified

* No public URL exists; "works from another network" is **unverified**. The planned outside-network validation is in `deploy/static/README.md`.
* Keyword ranking only; coverage is two documentation sets; the snapshot does not update; no permission or service-health claim.
* Browser timings are loopback measurements on one machine; behaviour on low-end phones, slow networks and other browsers (Firefox, Safari) was **not** tested.
* Rights: verified at the licence-file level for the pinned commits; website terms of the upstream projects, contributor-level provenance and trademark policies were not reviewed; the Apache-2.0 approach is conservative but not legally reviewed.
* The repository has no LICENSE file for ContextForge's own code (owner decision before any repository is made public).
* Not retested this phase: the 3-node experiments (nothing in that path changed; Phase 6 rev2 artifacts are cited unchanged).
* The `/readyz` readiness cost on larger corpora, the malicious-superuser case and a second real OpenSearch cluster remain unverified, as listed in the Phase 6 report.

## 9. Remaining actions (exact)

1. Codex: independent review completed; see `PHASE_07_REVIEW.md` and `PHASE_07_CLOSURE.md`.
2. Owner: decide the items in `docs/PUBLICATION_PACKET.md` §8 (data list, withheld items, destination and name, `noindex`, removal contact, licence for the code).
3. After approval only: publish the approved bundle (`deploy/static/README.md`), then run the outside-network validation and record the exact URL and results. Until that is done no one may claim a working public link.
4. Optional later: client-side semantic search (needs a size/CPU benchmark and a redistribution check); a separate, clearly labelled live mode only if a provider that supports the isolation requirements is found.

## 10. Reproduce

```bash
scripts/dev-up.sh                                  # dev stack with the ingested corpus (Phases 1-6)
.venv/bin/python scripts/phase7_bundle.py          # export, evaluate, build, review, scan, hash → data/local/publication/
.venv/bin/python deploy/static/verify_bundle.py data/local/publication/bundle data/local/publication/BUNDLE.json
(cd web && npm run check && npm run smoke:showcase)
.venv/bin/python scripts/phase7_runtime_footprint.py   # starts/stops only the cfx6 experiment containers
```

Final bundle: `snapshot-v1-f0a207f6d27a`, fingerprint `f0a207f6d27a0fb139e948d89756e6ccba88b58937e9044af00e57f970d0ed90`; per-file SHA-256 in `docs/PUBLICATION_PACKET.md` §2.

## Independent review follow-up

See `PHASE_07_REVIEW.md` for the independent verification, narrow fixes, revised bundle and updated test counts. Original results and sizes above describe the earlier release candidate. The revised `PUBLICATION_PACKET.md` is the current proposed payload. No publication is authorized.

## 11. Final real-browser verification of the revised release (after Codex's review)

Requested after `PHASE_07_REVIEW.md`: rerun the full static Chrome gate against the revised production bundle and confirm the exact manifest. Run on 2026-12-24 (UTC) on the same Mac as before (Chrome 159, headless, loopback). All figures below were observed in this session.

| Step | Command | Result |
|---|---|---|
| Port 4173 | `lsof -i :4173`; `nc -z 127.0.0.1 4173` | **free** (no previous smoke server was running, so nothing had to be stopped). Afterwards ports 4173-4175, 8000, 3000, 8100 were closed and no `serve.mjs`/smoke/Chrome process remained. |
| Manifest | `shasum -a 256 data/local/publication/BUNDLE.json` | `aa146323fd0a4990ca0250eb117379ca6bd4cd580dea70bed4c0a48bb01faf49`, equal to the value in `PHASE_07_REVIEW.md` |
| Bundle vs manifest | `deploy/static/verify_bundle.py` on `data/local/publication/bundle` and on `web/showcase/dist` (the directory the gate serves) | both **OK**: exactly 11 files, 2,402,431 B, every size and SHA-256 equal. The 11 per-file hashes (first 20 hex) all appear in `PUBLICATION_PACKET.md` §2 (0 mismatches). Re-verified after the gate and after `npm run check` rebuilt `dist`: still identical. |
| Static gate | `cd web && npm run smoke:showcase` | **67/67 passed, 0 failed**, exit 0 (all checks listed in section 5, including six corrupted/missing-file variants failing closed, 14 varied arbitrary queries equal to an independent Node run, zero non-static requests, no console errors) |
| Backend | `ruff check src tests`; `ruff format --check src tests`; `mypy`; `pytest tests/unit` | clean; 118 files formatted; 57 source files, no issues; **722 passed** |
| Web | `cd web && npm run check`; `npm audit --omit=dev` | exit 0; **354 tests passed** (11 files); 0 vulnerabilities |
| Integration | `scripts/test-integration.sh` (real PostgreSQL + OpenSearch + model; `contextforge_test` only) | **381 passed** in 3 min 45 s |
| Preservation | `reconcile --no-repair`; `git status eval/` | clean; no change under `eval/`; `FROZEN.json` still `e024f080…`. The synthetic/dev records and the owner's other containers were untouched; no `cfx` container exists. |

Measurements from this run (overwrote `ops/measurements/phase7/showcase-browser.json`; same artifact fingerprint `f0a207f6d27a…`): first visit 12 requests / 604,514 B on the wire; cold first visit to results ready 236 ms; warm reload 118 ms; ranking median 1.8 ms, p95 2.4 ms over 48 queries; 4x-throttled main thread median 8.1 ms; JS heap 7.27 MB. They are one run on one machine over loopback and differ from the first run only by timing noise (≈ 4 ms warm reload, 23 B on the wire).

Not done and not claimed: Firefox, Safari, other devices or networks; no outside-network test (nothing is published); the held-out split was not touched; the rights items and owner decisions in `PUBLICATION_PACKET.md` §7-8 remain open. Nothing was committed, pushed, published or deployed; HEAD is still `fda4c3b`.
