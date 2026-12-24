# Phase 5 report: interactive search, evidence and diagnostics UI

Date: 2026-12-23 (local clock). Implementation agent: Claude Sonnet 5.5. **Status: implemented and verified locally; awaiting Codex's independent review. Phase 5 is uncommitted; nothing was pushed, deployed or exposed beyond 127.0.0.1. I did not start Phase 6.**

## Verdict

> **Superseded in part by sections 8 and 9.** Section 8 records Codex's proxy corrections and UI redesign and the browser gate it could not complete; section 9 records that gate run to completion (164/164 live checks, 206 frontend tests) and the genuine regressions it found and fixed. The numbers in section 3 describe the pre-polish UI.

A responsive, original Next.js/TypeScript workspace (`web/`) now sits on the real, verified ContextForge API: public search in three modes with filters and a ranking inspector, a Context API explorer, source/readiness status and an opt-in synthetic sandbox. Every query in the running UI reaches the real stack through a narrow same-origin proxy; the only fixtures are test-only. 174 frontend tests, 62 live-browser checks against the running stack, and the full backend suites (516 unit, 291 integration) pass. The Phase 4 gate is unchanged: no backend behaviour was modified (this phase added no Python source), the genuine corpus and frozen benchmark are intact.

What this is not: a hosted site, a production service, a live view of the upstream projects, or evidence of anything about performance, scale or availability. The sandbox is synthetic and local.

## 0. Baseline

* Phase 4 was committed locally as `58f154e` first (72 candidate paths scanned for secrets, the DB password, `.env`, weights, tokens, caches and personal data: none; 516 unit tests and lint passed before the commit). The commit followed the owner's explicit authorization in the task message; nothing was pushed.
* Phase 5 changes are uncommitted: `web/` (source, tests, lockfile, e2e script), `scripts/web-up.sh`, `scripts/web-down.sh`, `.gitignore`/`.env.example` additions, README/architecture/report documentation. No Python source, migration or test changed.

## 1. Architecture and startup

* **Stack:** Next.js 16.5.3 (App Router, Turbopack), React 19.3.1, TypeScript 5.9.3 strict (+`noUncheckedIndexedAccess`), zod 4.6.7 for response contracts, `server-only`; plain CSS with design tokens (no UI framework, no web fonts, no third-party origins, no images). Dev: vitest, Testing Library, ESLint (`eslint-config-next`), `playwright-core` (drives the system Chrome; no browser download). All versions are exact-pinned with `package-lock.json`; Node 22 via `web/.nvmrc` and the project-local `/opt/homebrew/opt/node@22/bin` (no global change). `npm ci` and `npm install` reached the public registry; nothing was blocked.
* **Proxy (`src/lib/server/proxy.ts`, route handlers under `src/app/api/cf/`):** fixed upstream paths (`/v1/public/search|context|sources`, `/readyz`, and `/v1/sandbox/search|context` only when enabled); inputs validated and re-serialised, unknown parameters dropped; context bodies accept exactly five fields, so a forged `tenant_id`/`corpus_id`/`groups` is rejected before any upstream call; body 4 KiB, response 2 MiB, timeout 15 s (config 1-30 s), redirects refused; loopback `Host` only and same-origin `Origin`/`Sec-Fetch-Site`; `Cache-Control: no-store`; the API's own error envelope (or a generic one) is returned, never exception text or upstream headers; the module never logs. The API base is server-side configuration (loopback enforced unless `CONTEXTFORGE_WEB_ALLOW_REMOTE_API=true`) and is not in any browser asset (grep of `.next/static` found neither the address nor the variable name).
* **Startup:** `scripts/web-up.sh [--dev] [--sandbox] [--no-docker] [--rebuild]` starts ContextForge's own Docker services (`docker compose up -d --wait`), the API (`127.0.0.1:8000`) and the web app (`127.0.0.1:3000`), refuses to start on a port held by something else, records PIDs in `data/local/run/`, waits for readiness, and prints the addresses. `scripts/web-down.sh` stops only those processes (`--stack` also runs `docker compose stop`; volumes and data are never removed). Production (`npm run build && npm run start`) and dev (`npm run dev`) modes both work. No script pushes, deploys or opens a tunnel. (Bug found and fixed while testing: a UTF-8 ellipsis directly after `$API_PORT` made bash treat it as part of the variable name.)

## 2. What was built

* **Search (`/`)**: truthful landing (corpus counts and "snapshots, not a live view" from `/v1/public/sources`; example chips run real queries), keyboard submit, Keyword/Semantic/Hybrid with one-line definitions, section or document granularity, source-type/repository/issue-state filters (repository options come from the sources endpoint), opted-in labelled keyword fallback, loading skeletons, `has_more` pagination capped by the API window with **no global match count**, a note that the candidate window may be incomplete even when `results_bounded` is false, distinct states for empty results (never claims absence), authority failure ("nothing was shown and no fallback was used"), semantic unavailability, rate limiting, timeouts, unreachable API, malformed responses and degraded keyword results. Overlapping requests are aborted and late responses are discarded by sequence number. Issue results are badged "local-only" (rights unreviewed).
* **Ranking inspector**: per-arm rank and *raw* score (explicitly "cannot be compared or turned into a percentage"), RRF terms recomputed from the server's `k` and the verified ranks and checked against the server's fused score (a mismatch would be displayed), a share bar built from those actual terms, identity (source/parent/record IDs, path, version), source/indexed/verified timestamps with the API's verification semantics and the pinned-snapshot caveat, rights and attribution. No invented confidence metric. On narrow screens it scrolls into view and takes focus.
* **Context API explorer (`/context`)**: real `POST /v1/public/context` (mode, max items 1-20, budget 64-8,000), limit/used/remaining, truncated/omitted counts and the `incomplete` explanation from the response, the budget labelled "estimated tokens of the evidence JSON, not a model tokenizer and not a cost" with the 2,000 default and the separate 64 KiB byte cap, evidence cards (plain text), escaped response JSON with copy, curl example with placeholders only (`$CONTEXTFORGE_API`, `$CF_DEMO_TOKEN`).
* **Sources (`/sources`)**: readiness checks and capabilities (public-scope vector coverage), per-source cards from real fields only: status, last attempt/success, pinned vs ingested commit, commit time, page/section counts, fingerprint, issue sync watermark and first-run scope, last error, rights, licence, attribution; unknown timestamps are "unknown".
* **Sandbox (`/sandbox`)**: disabled (and 404 at the proxy) unless `CONTEXTFORGE_WEB_SANDBOX=true` on a profile other than `public`; the page declares all data synthetic, local and independent of the public dataset. Two independent sessions with their own tokens (password inputs), request state and results; permission-filtered search and context evidence through the real `/v1/sandbox/*` endpoints; "capture as before" + re-run produces a comparison (unchanged / moved / new version / new / not returned now) from repeated live requests, with the explicit caveat that a missing result is never evidence about what exists; walkthrough text that refers only to the operator CLI and contains no executable control. The browser has no tenant/user/group/ACL parameter anywhere.
* **Rendering safety:** React text nodes only; `<mark>` is the sole markup, produced by an explicit tokeniser (other angle brackets stay literal text); ESLint forbids `dangerouslySetInnerHTML` and `console`; links only for `https://github.com` (no credentials/ports), `.invalid` sandbox URLs are non-navigable labels, anything else is inert text; strict zod schemas drop unknown fields and turn any mismatch into "Unexpected response"; strict CSP, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.
* **Design:** warm-neutral palette with one teal accent, serif display type and system sans text, light and dark schemes, focus rings, skip link, `prefers-reduced-motion`, UI-native inline icons, no marketing filler.

## 3. Tests and results (2026-12-23, pinned local stack)

| Check | Result |
|---|---|
| `npm run lint` (ESLint 9) / `npm run typecheck` (tsc strict) | pass / pass |
| `npm test` (vitest + jsdom) | **174 passed** in 8 files |
| `npm run build` (production, Turbopack) | succeeds; 12 routes, all dynamic |
| `npm run smoke` (real Chrome, live API + web + sandbox) | **62/62 checks passed** |
| `ruff check` / `ruff format --check` / `mypy` (strict) / `uv lock --check` | pass / 101 files / 53 files / 59 packages |
| `uv run pytest` | **516 passed** (Phase 4 closure number) |
| `scripts/test-integration.sh` | **291 passed** (real PostgreSQL 16.16 + OpenSearch 2.19.9 + real model, 2:38) |
| `contextforge reconcile --no-repair` | scanned 1,318, ok 1,318, no findings (1,306 public + 12 synthetic) |
| `contextforge eval identity` | authority `8576c97d…e6e964`, index `5f3c4ca0…dc1ec`, 1,205 eligible: equals the supplement |
| Frozen files | `FROZEN.json` / `qrels.jsonl` / `queries.jsonl` / supplement unchanged (`e024f080…`, `a17a0804…`, `742fd8e4…`, `3aa545ab…`) |

**Frontend unit/component tests (fixtures are test-only; the application never imports them):** response parsing and unknown/malformed shapes; XSS (`<img onerror>`, `<script>`, `javascript:`/`data:`/look-alike-host/credential/port URLs); snippet tokeniser edge cases; controls (mode, granularity, every filter, degraded opt-in) asserted against the actual request parameters; `has_more` pagination and window end; empty, error (7 API outcomes plus malformed, network, abort), degraded and authority-unavailable states; budget display, curl placeholders, JSON escaping and copy; sources rendering of unknown values and a not-ready service; late-response race and abort-on-new-search; the inspector's RRF numbers; proxy allowlist (13 invalid inputs, 14 invalid context bodies), forged identity fields, token validation and header-only transport, sandbox 404 when disabled or on a public profile, error/timeout/oversize/non-JSON mapping with no exception text, no upstream headers, `no-store`, loopback `Host`/`Origin` guard, console silence with canary query text, base-URL validation; sandbox token hygiene (password input, absent from URL/body/DOM text/web storage, wiped on 401, Clear, `pagehide` and unmount), independent sessions, before/after diff classification; WCAG AA contrast (4.5:1) of every text/background token pair in light and dark.

**Live smoke (`web/e2e/live-smoke.mjs`, real queries on the real corpus, Chrome 1280x900 and 390x844):** landing corpus strip from `/sources`; **three modes x two arbitrary queries** (keyword, semantic, hybrid) each returning verified results with only `https://github.com/` links and the served mode named; filters (documentation + `fastapi/fastapi` + document granularity) restricting results; inspector with RRF `k = 60`, both arms, verification time and snapshot semantics; page 2 starting at rank 11; a **real** no-result query (`zzzzqqqxxxyy`) with the non-absence wording; no request ever left the origin and no page/console errors; no horizontal overflow on desktop or mobile for search, context, sources and sandbox; keyboard: autofocused search box, Shift+Tab reaches the skip link, it jumps to `#main`, focus rings are visible; computed contrast of every enabled button/link >= 4.5:1 on the results and sandbox pages; mobile inspector scrolls into view; Context explorer real request (budget limit/used from the response, JSON is `context/1`, placeholder-only curl) and a 64-token budget legitimately returning nothing; sources page with three real sources, readiness and the pinned commit, no sandbox data on public pages; **controlled unavailability**: a second, isolated web server (`:3100`) pointed at a closed port shows "not reachable", no results, no fake data (no unrelated service was disturbed); **synthetic persona walkthrough**: operator-issued tokens (0600 files, never printed) for bob and dana, bob sees the project ticket and dana does not, every sandbox URL is a non-navigable label, the operator removes bob from `project-atlas` by CLI and the next search shows the ticket as "not returned now" with no reindex, recovery restores it, tokens appear nowhere in the DOM outside the password inputs, URLs, web storage or cookies, revoking bob's sessions by CLI makes the next search show "Authentication required" and clears that token while session B is untouched, and a reload clears every token. Tokens were revoked and their files deleted afterwards. Screenshots were written to the git-ignored `data/local/screens/` (they contain real documentation excerpts and are not committed).

## 4. Defects found by the new tests and the live run (all fixed)

* The Context form's budget input had `step=50` with `min=64`, so the default budget (2,000) made the form **invalid** and browsers silently blocked submission. Caught by a component test; the step was removed and the form no longer relies on native validation.
* A shared `.small` text utility overrode the colour of `.btn.small`, rendering primary buttons with grey text on teal (contrast failure). Caught by looking at the live screenshot and a computed-colour probe; button size class renamed, and the smoke test now measures computed contrast of every enabled button and link.
* No favicon (a 404 console error): added an inline icon.
* On mobile the ranking inspector rendered far below the results with no cue: it now scrolls into view and takes focus, with a live check.
* The `web-up.sh` variable-name bug above; and over-strict first drafts of a few test assertions (documented in the diff).

## 5. Known limitations and honesty notes

* **Local only.** No deployment, public link, tunnel, authentication product or rate limiting exists; the proxy's loopback/Origin guards protect a developer machine, not a public site. Cross-browser testing was limited to Chrome; no screen-reader session was run (semantics, labels, live regions and focus handling were built and tested, not audited by assistive-technology users).
* **Contrast and layout** were verified by computed styles and screenshots, not by a design review; visual polish beyond that is a judgement call for the reviewer.
* **Example chips** are static strings that run real queries; they are not generated from corpus statistics (the API exposes no such endpoint and none was added).
* **Source freshness**: the UI states snapshot/sync facts as reported; the corpus was last synchronised before this phase and `eval`-relevant data were not touched. Issue excerpts are local-only and must not be republished.
* **Phase 4 limits stand**: demo-only sessions (not an IdP), the snapshot-to-response window, bounded recall (a hidden or stale candidate can occupy a window slot), no ranking/timing indistinguishability, estimator approximation (one evidence item costs roughly 400-600 estimated tokens, so small budgets return nothing), a shared physical index for the synthetic sandbox (accepted only for local synthetic experimentation), and no multi-node, load or availability evidence. The frozen benchmark protocol (isolated public-only mirror, approximate-HNSW variation) is unchanged.
* **The sandbox demo state** (12 synthetic records seeded and projected in the development index) is unchanged from Phase 4; the smoke test restores bob's group membership and revokes its demo sessions.
* The Next.js dev server was not exercised under the smoke test (the production build was); `npm run dev` starts but is not part of the acceptance evidence.

## 6. Plan (not a claim) for any public exposure

A public demo needs: a **physically separate, rights-reviewed public-only corpus and index** (a filtered alias on the shared index is not separation; issue excerpts are local-only and would be excluded unless rights are cleared), the sandbox confined to a local/deployment profile that is never enabled publicly (`CONTEXTFORGE_WEB_PROFILE=public` already forces it off), identity/network/quota/concurrency/availability review, and probably a **static, browser-side search fallback** (a pre-built index of the permitted documentation, shipped as static assets with the pinned-snapshot dates stated) for when no always-on backend is available. None of this exists, none is claimed, and no live, always-on or public link is promised. These items belong to the Phase 6/7 acceptance criteria already recorded.

## 7. Hand-off for Codex

1. `scripts/web-up.sh --sandbox` (or `--no-docker` if services are up), open `http://127.0.0.1:3000`; `cd web && npm run check && npm run smoke` (the smoke test needs the stack up, the sandbox seeded and projected, and Chrome); backend: `.venv/bin/pytest -q`, `scripts/test-integration.sh`.
2. Read first: `web/src/lib/server/proxy.ts` (the whole trust boundary), `web/src/lib/safe.ts`, `web/src/lib/client.ts`, `web/src/components/SandboxWorkspace.tsx`, then the tests.
3. Adversarial checks worth repeating: `curl` the proxy with a foreign `Host`/`Origin`, forged body fields, an oversized body, a token in the query string; grep `web/.next/static` for the API address; type a token into the sandbox, then check page source, storage and network panel.
4. Owner decisions: commit Phase 5; whether the example chips should eventually be generated from corpus metadata (needs an API addition); how to approach the Phase 6/7 public-profile separation.
5. State left behind: Docker services running, 12 synthetic records seeded, web and API processes stopped (`scripts/web-down.sh`), no live sessions, no token files.


## 8. Phase 5 review follow-up (Codex, 2026-12-23)

**Disposition:** all three targeted proxy corrections and the UI redesign are implemented. The automated suites and real HTTP checks passed. The complete real-browser gate remains outstanding (environment limitations below); do not close Phase 5 on the strength of the earlier screenshots or claim deployment readiness. Phase 4 HEAD `58f154e` is unchanged. No commit, push, public exposure, new dependency, paid service, or Phase 6 work.

### Changes and regression evidence

- **Bounded streaming:** the Context body is read from the stream with a 4,096-byte cap, an early declared-length guard, a 5-second body deadline and request-abort handling. The reader stops before further reads on overflow and attempts cancellation without waiting on the stream's cancel callback. Strict UTF-8 decoding happens only after the cap. Generic 400 (invalid/read failure), 408 (deadline) and 413 (oversize) errors are distinguishable. Tests exercise early rejection and cancellation, a stream that stalls or lies about length, split multi-byte sequences, exact byte limits, invalid UTF-8 and stream failure.
- **Error boundary:** an explicit status/code allowlist maps known upstream errors to fixed safe messages; valid FastAPI UUID4 hex IDs are preserved and invalid IDs in recognized error envelopes are replaced with generated UUID4 IDs. Unrecognized/malformed errors become fixed gateway errors; no arbitrary upstream error messages, exception strings or credential canaries are reflected. The single upstream deadline covers both fetch and streamed response; a 504 timeout is distinct from a 502 oversized or unreadable response. Preserve no-store and distinct semantic, authority, authentication, quota and timeout states. Successful search/context payloads are still checked by strict client schemas and rendered as text; this is not a defense against an intentionally malicious authority returning a valid success document.
- **Exact local origin:** validated loopback hosts/ports, canonical HTTP origin matching (including scheme and port); no trust in forwarded headers; rejects null/malformed/cross-site origins.
- **Design:** original compact identity, ink/slate neutrals, teal accent, system light/dark palettes, modern sans with monospace evidence, consistent spacing/controls, prominent search, working example queries, succinct actual corpus status and freshness disclosure. Scan-friendly result rows share a desktop workbench with focused ranking/fusion/provenance inspector (mobile scroll-to-focus and close/focus return); Ctrl/Command+K focuses search. Context API uses a request/evidence workspace with real budget and JSON. Sources groups real readiness/snapshot details; the synthetic sandbox retains distinct independent sessions and comparisons. The data contract and supported modes are unchanged.
- **Additional narrow safety fixes:** allowlisted repository-license links rather than trusting a source URL; replacing or clearing a sandbox token aborts its outstanding request, discards previous result/baseline/evidence, and ignores obsolete responses. Numeric session generations (never secret keys) reset evidence, and unique field/radio IDs keep forms independent. Regression tests added. No new session minting or membership mutations in this follow-up.

### Actual verification

| Check | Observed outcome |
|---|---|
| `cd web && npm run check` (Node 22) | ESLint and TypeScript clean; **203 tests passed** in 8 files (81 proxy cases, 29 additional frontend tests overall); production build succeeded. |
| Backend lock, Ruff, format, strict mypy | Passed. |
| Backend `.venv/bin/pytest -q` | **516 passed**, 291 integration deselected. |
| Dedicated integration suite (real PostgreSQL, real OpenSearch and cached BGE model) | **291 passed**, 516 deselected, 187.29 s; test database verified before running. |
| Real Next HTTP proxy | Two queries × BM25/vector/hybrid, six 200s with 10 results each (60 actual retrieved hits including possible overlaps); no-store. Valid 64-estimated-token Context returned 200 and no evidence; readiness/sources 200. Scheme/port mismatches, invalid/null/foreign-shaped origins and malformed port were 403; oversized body 413, invalid UTF-8 400, sandbox missing token 401. |
| `contextforge reconcile --no-repair` | 1,318/1,318 clean, no findings or repairs. |
| `contextforge eval identity` | 1,205 eligible records, 162 documents; authority `8576c97d…e6e964` and index `5f3c4ca0…dc1ec` match frozen supplement. |
| Git | HEAD `58f154e`; no diff in Python source/tests, Python dependency lock or frozen query/judgment/identity files; `git diff --check` clean. |

### Browser and responsive visual gate (incomplete)

- `npm run smoke` was attempted; headless Chrome terminated with SIGABRT before running the browser assertions. The earlier implementation agent's 62 checks refer to the pre-polish UI and are not proof for this version. The test script now adds a matrix of all four pages and the ranking inspector at 1280×900, 390×844 and 320×760 with both system color schemes, checking computed button/link contrast, horizontal overflow and errors and saving viewport screenshots for 1280 and 390. Expected paths are `data/local/screens/polish-{landing,ranking,context,sources,sandbox}-{1280,390}-{light,dark}.png`; **no such screenshots were produced by this failed run**. The paths are git-ignored. Script syntax and lint rechecked.
- Interactive browser fallback loaded the genuine search landing in dark system theme with the real 1,205-section / two-snapshot status. Inspected the desktop viewport screenshot and a narrow responsive search/error screenshot (document width matched effective viewport width 312 CSS px; nominal override 390px). The example query triggered the built-in network-error state when the temporary server had stopped; subsequent browser navigation refused loopback even though the shell's HTTP probes worked after restarting the app. Browser screenshots were inspected in-session only and not exported; the full responsive/dual-theme and real interaction matrix is **not verified**. Both palettes have automated design-token contrast checks; these do not replace computed browser contrast or accessibility audits.
- To finish this gate independently: start `scripts/web-up.sh --no-docker --sandbox` from a normal local terminal and run `cd web && npm run smoke`. Inspect the viewport images (do not publish raw issue excerpts). This also re-exercises the actual sandbox permission walkthrough. Resolve any failures before closing Phase 5.


### Final state

The ContextForge web/API process session was terminated; ports 3000 and 8000 were confirmed closed. Docker services and their volumes were left in place. No demo sessions were minted or operator membership/data changed by this follow-up, and no new token files or exported browser screenshots were created. All Phase 5 changes remain uncommitted for independent review.


## 9. Browser gate completed (2026-12-23, real local stack)

Section 8 left the real-browser gate open because headless Chrome aborted in Codex's executor. In this session Chrome (system install, driven by `playwright-core`) ran normally against the real stack (`scripts/web-up.sh --sandbox`, API `:8000`, web `:3000`, production build), so the gate was run, extended and passed. Nothing was mocked: every query hit the real API and index; sandbox tokens were minted by the operator CLI into 0600 files, never printed, revoked and deleted afterwards.

### What was verified

| Area | Evidence |
|---|---|
| **All four pages x 3 viewports x 2 themes** (Search, Context API, Sources, Sandbox at 1280x900, 390x844, 320x760; light and dark via `prefers-color-scheme`, reduced motion) | per combination: no horizontal overflow, no page/console errors, computed contrast of every enabled button/link >= 4.5:1; 48 viewport screenshots in the git-ignored `data/local/screens/polish-*` (1280 and 390 only) were inspected by eye as well |
| **Ranking inspection** (results + open inspector, all 6 viewport/theme combinations, plus the live Hybrid flow) | RRF `k = 60`, both arms with ranks, raw scores and RRF terms that sum to the fused score, share bars, identity, source/indexed/verified times with the API's snapshot semantics; on a phone the panel scrolls into view; overflow- and audit-clean |
| **Accessibility audit** (`auditPage`, computed styles and DOM, on every page/viewport/theme and on the open inspector, a keyboard session, sandbox results and sandbox context in dark at 390px) | `lang`; exactly one `h1`; no heading-level jumps; header/nav/main/footer landmarks; no duplicate ids; every form control and button/link named; `role=tab` has `aria-selected`; targets >= 24x24 CSS px (inline text links exempt); inline emphasis stays inline; **contrast of every visible text run** (>= 4.5:1, 3:1 for large text), not just buttons |
| **Keyboard-only use** | Ctrl+K focuses search; typing + Enter searches; Enter on *Inspect ranking* opens the inspector and **moves focus into it**; Close returns focus to the result's Inspect button; arrow keys change the radio-group mode; Shift+Tab reaches the skip link and Enter jumps to `#main`; focus rings are visible (computed outline) |
| **Context API** | real `context/1` request on desktop and phone (budget limit/used from the response, JSON equals the real response, placeholder-only curl), and a 64-token budget legitimately returning nothing with the explanation |
| **Sandbox (synthetic)** | persona walkthrough: bob (project-atlas) finds the project ticket, dana (no groups) does not, operator CLI removes bob from the group and the next search shows "not returned now" with no reindex, recovery restores it, revocation yields "Authentication required" with that token cleared while session B is untouched, reload clears every token, no token in the DOM outside password inputs, URLs, web storage or cookies; **plus** search and Context evidence in dark mode at 390px with a fresh token, synthetic labels visible, audit clean |
| **Controlled unavailability** | an isolated second web server on `:3100` pointed at a closed port shows "not reachable", no results, no fake data; the main stack was never disturbed |
| **Totals** | `npm run smoke`: **164/164 live checks passed** (122 before the extended audit was added) |

### Genuine regressions found by this gate and fixed

1. **Banner emphasis rendered as block elements.** `.banner b { display: block }` was meant for the banner title but also hit inline `<b>` inside the "How to read freshness" paragraph on the Sources page, breaking sentences into separate lines (seen in the 1280 light screenshot, not by any earlier check). The title is now `<strong class="banner-title">`; the audit fails if inline emphasis ever renders as a block.
2. **No `h1` once a search had run** (the landing hero is replaced by results): added a screen-reader-only `h1` "Search results"; and **result titles (`h3`) sat directly under the `h1`**: added a screen-reader-only `h2` "Results". Regression tests assert one `h1` and no level jumps.
3. **Keyboard focus did not move into the ranking inspector on desktop.** The panel comes after the whole result list in tab order, so a keyboard user would have tabbed through every result to reach it. Focus now moves to the inspector heading on every viewport (scroll-into-view stays mobile-only); Close already returned focus. Regression test added.
4. **Standalone source links were 21 px tall** (below the WCAG 2.2 minimum target size of 24 px): minimum height 28 px.

None of these needed a backend change. The Codex-reviewed proxy code, schemas and API contracts are untouched by this pass.

### Final verification

| Check | Result |
|---|---|
| `cd web && npm run check` (ESLint, `tsc --noEmit`, vitest, production build) | clean; **206 tests passed** (203 + 3 regression tests); build succeeds |
| `npm run smoke` (live Chrome, real stack) | **164/164** |
| `ruff check` / `ruff format --check` / `mypy` strict / `uv lock --check` | pass / 101 files / 53 files / 59 packages |
| `.venv/bin/pytest -q` | **516 passed** |
| `scripts/test-integration.sh` (real PostgreSQL 16.16, OpenSearch 2.19.9, cached model) | **291 passed** in 184 s |
| `reconcile --no-repair` | scanned 1,318, ok 1,318, no findings |
| `eval identity` | authority `8576c97d…`, index `5f3c4ca0…`, 1,205 eligible: equals the frozen supplement |
| Frozen files | `FROZEN.json` / `qrels.jsonl` / `queries.jsonl` / supplement unchanged (`e024f080…`, `a17a0804…`, `742fd8e4…`, `3aa545ab…`) |
| Git | HEAD `58f154e` (Phase 4 baseline); no Python source, test, migration or lock changed; Phase 5 files uncommitted |

### Limits that remain (not closed by this gate)

* Chrome only (one engine, system version); no Safari/Firefox run and **no assistive-technology (screen-reader) session**: the audit checks structure, names, targets, focus and contrast, and cannot establish how a screen reader announces the live regions or the inspector.
* The contrast audit skips text over gradients/images (none are used for text) and disabled controls (exempt by WCAG); dark/light themes follow the system setting only (no manual toggle exists).
* The sandbox permission walkthrough ran on desktop (light) and the dark/390 px flow covered search, context evidence and rendering; the revocation path was exercised on desktop only.
* The dev server (`npm run dev`) was not part of the gate; the production build was.
* Local only, no deployment, no performance or availability claim; all Phase 4 limitations stand.

### State left behind

Docker services running; web and API processes stopped (ports 3000/8000 confirmed closed); 12 synthetic records seeded as before; bob's `project-atlas` membership restored; no live sessions; no token files; screenshots remain only in the git-ignored `data/local/screens/` (they contain real documentation excerpts and must not be committed). Phase 5 stays uncommitted and Phase 6 was not started.
