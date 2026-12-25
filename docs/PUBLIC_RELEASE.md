# ContextForge public release

Owner approval: 2026-12-23, local date, in the project conversation (publication of the reviewed snapshot and separate source repository). The Phase 7 local implementation closure preceded publication.

## Published destinations

- Source repository (public, project-owned code MIT): https://github.com/Ankita2525/ContextForge
- Static demo repository (public, Issues enabled for removal requests): https://github.com/Ankita2525/contextforge-demo
- Public demo: https://ankita2525.github.io/contextforge-demo/
- GitHub Pages deployment: https://github.com/Ankita2525/contextforge-demo/actions/runs/51526813194 (completed successfully)
- Initial source revision: fb625ad (clean source snapshot). Initial demo revision: d0ec2e3.
- Snapshot version: snapshot-v1-f0a207f6d27a. BUNDLE.json SHA-256 aa146323fd0a4990ca0250eb117379ca6bd4cd580dea70bed4c0a48bb01faf49.

## Publication validation

- Both repositories were confirmed public via GitHub API. Demo uses standard GitHub Pages with pinned official Actions; the deployment job completed successfully.
- Independently fetched all eleven files via their public HTTPS URLs: HTTP 200, approved lengths and SHA-256 matched for all 11/11. No change was made to the approved site bytes.
- Opened the actual public site in ChatGPT's browser: index loaded, correct snapshot and 1,198 sections/160 pages. Real queries returned results for ten substantive requests (FastAPI and OpenSearch); one arbitrary unmatched token returned no results. Verified the ranking inspector showed per-term contributions and BM25F score, and the Evidence page displayed measured local system data. This was a public URL test, not a separate physical network/device benchmark. No claim of full cross-browser/device or production uptime validation.
- Source scan: public release was assembled from tracked and reviewed new source files in an independent Git repository with a GitHub noreply author. Gitleaks findings were reviewable SHA-256 metadata, ordinary implementation-plan prose and the deliberate synthetic token test. Demo scan had zero findings. Checked configured token/password/secret-value matches in source: none. Omitted internal handoff prompts, actual issue titles from the early report, local commit history, real data, credentials, downloaded corpora and model weights; upstream notices kept. Original private local history was preserved.
- Source CI (`.github/workflows/ci.yml`) fetches the pinned model and source snapshots before the integration tests (no paid services). It passed on the initial release (`fb625ad`, 2026-12-24) and on the Phase 8 update (`2bc4086`, 2026-12-25): the unit job ran 721 tests (1 skipped: it needs a locally built bundle) and the integration job passed 381 tests against real PostgreSQL and OpenSearch. The frontend tests and the real-Chrome gate are not part of CI; they are local verification.

## Maintenance

The original local development history remains private. Future updates require reviewed changes and a fresh scan; do not publish local history. Preserve third-party licences and retain the seven held sections. Both public links can be shared without the user's computer running. The public static demo searches a fixed snapshot; the live synchronized, hybrid/verified system remains local. No mandatory hosting or AI API expenditure was introduced, and no payment details were requested. Future refresh requires a renewed bundle approval.

## Phase 8 public update — 2026-12-25

The owner approved the final video and authorized publishing the redesigned website and matching repository materials. The existing public demo URL is unchanged. The approved Phase 8 candidate has 11 files and 2,439,924 bytes; manifest SHA-256 `6dd83e82f5536711e89d147fe080c0e49394e809c2310cacbbea6e0396357d14`. All five snapshot data files and the ranking worker remain byte-identical to the initial release; the seven held sections remain withheld. The exact source-repository URL is allowed in the site header/footer. No live backend or paid service was added.

- Demo revision: `2ec21ee0e6cc026699181199044a708bded1859f`.
- [GitHub Pages deployment](https://github.com/Ankita2525/contextforge-demo/actions/runs/51843879977) succeeded. All 11 public HTTPS files returned HTTP 200 and matched the approved manifest independently.
- [Phase 8 release details](PHASE_08_RELEASE.md). The README now includes genuine screenshots and an architecture diagram; the product video and captions are distributed via [the release](https://github.com/Ankita2525/ContextForge/releases/tag/v1.0.0) rather than in the source history.
