# Publication approval packet: Snapshot-search static site

**Status: owner approved the reviewed release and the two-repository publication plan on 2026-12-23 (local date).** The owner must approve (or amend) this packet before any external step. Prepared 2026-12-23/24 for Codex review and owner decision. This is an engineering rights review, **not legal advice**.

## 1. What is proposed

A static website ("Snapshot search") that lets anyone type arbitrary queries and get genuine BM25-ranked results, computed in their own browser, over **1,198 documentation sections from 160 pages** of two open-source projects, each linking to the exact upstream file at a pinned commit.

| | |
|---|---|
| Snapshot version | `snapshot-v1-f0a207f6d27a` |
| Content fingerprint (SHA-256) | `f0a207f6d27a0fb139e948d89756e6ccba88b58937e9044af00e57f970d0ed90` |
| Index built | 2026-12-24 03:32:33 UTC (`built_at` in the manifest) |
| Corpus | 1,198 sections · 160 pages · 4,893 index terms · 66,302 postings |
| Sources | FastAPI documentation @ `7cc661ea2f63568045e62e654fb1f5dc7beabc71` (commit time 2026-12-22 21:11:46 UTC; MIT) · OpenSearch documentation @ `08a5949fe06f4037577e6d778b6065c8aebcf282` (commit time 2026-12-22 14:45:04 UTC; Apache-2.0) |
| Fetched by this project | 2026-12-23 03:30 UTC |
| Total size | 11 files, 2,402,431 bytes (≈ 604 KB on the wire for a first visit, gzip) |

**Not included, by construction and by scan:** GitHub issues (their rights are unreviewed and are excluded from every export), the synthetic sandbox, any tenant/user/session/token/ACL data, embeddings, evaluation queries/judgments/qrels, raw upstream files, screenshots, logs, credentials, e-mail addresses (other than documentation examples at `example.com`/`example.org`), local paths.

## 2. Exactly what would be public (every file)

Browser assets are public; the *whole* distributable was reviewed, including index terms and metadata (see §6). `BUNDLE.json` (kept beside the site, not served) lists the same hashes and is what the deploy workflow checks.

| SHA-256 (first 20) | Bytes | File | Contains |
|---|---:|---|---|
| `8dc88993188fa2f252bc` | 1,212 | `index.html` | page shell with a strict CSP `<meta>` (no inline script, same-origin only) |
| `4bbd120d14fa0f082078` | 320 | `theme-init.js` | applies the saved light/dark choice before first paint |
| `e91805695cc0c1c3aebf` | 276 | `icon.svg` | logo |
| `d38f868901caa8430c58` | 272,184 | `assets/index-SF4II4z4.js` | application (React + search UI) |
| `a99e3559770a45dad53c` | 15,160 | `assets/worker-7MotnDwB.js` | search engine in a Web Worker |
| `5a3d9f05893c7e1ea788` | 22,002 | `assets/index-B5XGFUkr.css` | styles (shared Phase 5 design system) |
| `ea830fd13bb2069d2eac` | 2,785 | `data/manifest.json` | version, fingerprint, build/commit/fetch times, per-source licence + attribution, counts, file hashes, BM25 parameters |
| `5ad7f9d1a6b1c9525277` | 1,467,184 | `data/docs.5ad7f9d1a6.json` | the 1,198 section excerpts (title, text ≤ 1,800 chars, anchor, pinned GitHub URL) + 160 page records (repo, path, blob SHA, page title, area) |
| `a9b18ac97884930a2fbc` | 603,428 | `data/index.a9b18ac978.json` | inverted index: stemmed terms → (section, title/body counts) and section lengths. **Derived only from the text above; re-derived and compared byte-for-byte by the build review** |
| `0db99700ca48df12d1d3` | 3,254 | `data/evidence.0db99700ca.json` | aggregate measurements shown on the Evidence page (no queries, judgments or text) |
| `b2104b117fe53f43fab7` | 14,626 | `data/NOTICES.b2104b117f.txt` | attribution, statement of changes, trademark notice, full MIT and Apache-2.0 texts, upstream NOTICE, and the MIT notice for the bundled software (React) |

## 3. Path-level inventory and exclusions

`publication/inventory/INVENTORY.md` (readable) and `inventory.json` (machine) list **all 162 upstream documents** with the pinned upstream URL, git blob SHA, section counts and status. Documents by status: 158 published, 2 held, 2 partially held. **7 sections are withheld** pending your decision:

| Withheld | Why |
|---|---|
| `docs/en/docs/deployment/cloud.md` (2 sections) and `deployment/fastapicloud.md` (3) | Vendor/sponsor promotional text naming commercial products and companies. MIT permits copying, but republishing marketing claims about third parties under this project's name is an endorsement question for you. |
| `tutorial/first-steps.md#step-5-return-the-content` (1) | Same promotional passage. |
| `history-design-future.md#history-design-and-future` (1) | Opens with a quotation from an unnamed third party (a user). A repository licence does not clearly cover a third party's quotation. |

To publish any of these, add your written approval here and remove it from `HELD_*` in `src/contextforge/publication.py`, then rebuild; the version and fingerprint will change.

Also scanned and **not** held (your call if you disagree): 8 published sections mention "FastAPI Cloud" as a product, factually (CLI/deployment instructions); 2 sections use blockquote formatting for the FastAPI author's own explanatory prose.

## 4. Licences, required notices and how they are met

Primary-source verification (2026-12-23): the upstream `LICENSE` (and OpenSearch `NOTICE`) files were fetched from `raw.githubusercontent.com` at the pinned commits and their git blob SHAs equal the allowlist's reviewed SHAs (`3e92463e…` FastAPI MIT; `67db8588…` OpenSearch Apache-2.0; `86cd7e62…` NOTICE). The exact texts are committed in `publication/notices/` and re-hashed on every export (the export refuses to run if one differs). Upstream statements at those commits: FastAPI README "licensed under the terms of the MIT license"; OpenSearch README "licensed under the Apache 2.0 License", NOTICE "Copyright OpenSearch contributors."

| Obligation | How the site meets it |
|---|---|
| MIT: include the copyright and permission notice | full licence text with "Copyright (c) 2018 Sebastián Ramírez" in `NOTICES` and on the Notices page |
| Apache-2.0 §4(a): give recipients a copy of the licence | full text in `NOTICES` |
| Apache-2.0 §4(b): prominent notice that files were changed | statement of changes in `NOTICES`; "modified excerpts" wording on the Notices page and Evidence page |
| Apache-2.0 §4(c)/(d): keep attribution notices; include the NOTICE text | per-source attribution on the Notices page; NOTICE text reproduced |
| MIT notice for bundled software (React 19.3.1, react-dom 19.3.1, scheduler 0.28.0; Meta Platforms) | licence text in `NOTICES`; the build checks these versions against `web/package-lock.json` |
| Trademarks (no endorsement implied) | trademark/no-affiliation statement in `NOTICES` and the footer |
| Source links | every result links to the exact file at the pinned commit |

## 5. Provider, cost and exposure

* **Recommended:** GitHub Pages from a **dedicated public repository** holding only the approved bundle, `BUNDLE.json` and the deploy workflow. Cost $0; no payment detail; no backend. Free-plan Pages requires a public repository. Limits (checked 2026-12-23): site ≤ 1 GB, soft 100 GB/month bandwidth, deploy ≤ 10 min. Alternative: Cloudflare (new account; needs its own review). See `docs/DEPLOYMENT_OPTIONS.md`.
* **Cost limit:** none required; nothing metered is used. If any provider asks for a card, stop.
* **What becomes public:** the 11 files above, the repository's contents, and the site URL. Query text never leaves the visitor's browser; the project adds no analytics, cookies or third-party requests (verified in a real browser: the page made no request outside its own origin). GitHub's Pages documentation states that visitors' IP addresses are logged for security purposes; host-side logging and caching are outside ContextForge's control.
* **Indexing:** the page ships `<meta name="robots" content="noindex">`. For a recruiter link you may prefer it indexable: your decision.

## 6. How the candidate was verified (evidence, all local)

* Build is deterministic: Claude's original candidate reproduced byte-for-byte in three rebuilds. Codex subsequently corrected the UI and notice; this packet identifies the revised release bytes.
* Independent artifact review (`verifyArtifact`): hashes, schema, equality with the export, and the **shipped index re-derived from the shipped text and compared byte for byte**. The artifact test file (40 tests) plants corruption of every file class and each is detected.
* Hygiene scan of every distributed file (`scripts/phase7_bundle.py`): no secrets, local paths, credentials, e-mail addresses, issue/sandbox/ACL/qrels markers, unexpected URLs or file types; 13 planted-violation tests prove the scanner catches each class.
* Real Chrome against the production build from a plain static file server under a sub-path: 67/67 checks (14 varied arbitrary queries agree with an independent run of the engine, no-result, filters, determinism, links, inspector, keyboard, light/dark, 320–1280 px, accessibility audit, six corrupted/missing-file variants all failing closed, zero non-static requests, no backend listening).

## 7. Remaining uncertainty (please decide or accept)

1. **Beyond the repository licence.** Verified: LICENSE/NOTICE/README statements at the pinned commits. Not verified: any separate terms on opensearch.org / fastapi.tiangolo.com for the rendered websites; the provenance of individual contributors' text; third-party material embedded in pages beyond what scanning found (copyright lines, licence statements, blockquotes: none besides the withheld quotation).
2. The Apache-2.0 compliance approach above is conservative but not legally reviewed.
3. Current OpenSearch Project trademark policy (https://opensearch.org/trademark-policy/) and FastAPI project trademark information were checked during Codex review; names are used descriptively, with a generic respective-owner/no-affiliation statement. This is not a legal clearance.
4. Whether to publish the withheld sections (§3).
5. Host-side logging and caching are outside this project's control.
6. The removal contact: the Notices page says to contact the owner "through the repository that publishes this site"; make sure that repository has a way to reach you.
7. Freshness: the snapshot is as of the commit times above and will not change until you approve a new one (`docs/SNAPSHOT_REFRESH.md`).

## 8. Owner-approved decisions

- Publish only the revised, reviewed 11-file snapshot (manifest SHA-256 aa146323fd0a4990ca0250eb117379ca6bd4cd580dea70bed4c0a48bb01faf49); keep all seven holds.
- Use public GitHub repositories ContextForge (project-owned source snapshot) and contextforge-demo (reviewed website plus deployment materials). Use GitHub Pages at no mandatory cost.
- Retain noindex. Use demo repository Issues for removal requests; project-owned code MIT, preserve third-party licences and attribution.
- Accept the remaining uncertainty in section 7 for this release. No live hosted backend or other paid service is approved.
- Source publication uses a clean snapshot (not the local Git history), omits internal prompts, credentials, local data, downloaded files, caches and model weights. Actual issue titles in the early report are withheld; URLs and measurements are retained.
- Deployment succeeded and all 11 public HTTPS files were verified against the approved manifest. Public browser search checks passed; see PUBLIC_RELEASE.md.
