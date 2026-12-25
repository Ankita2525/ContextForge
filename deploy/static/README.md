# Static showcase: deployment runbook

**Status:** executed for the initial release (2026-12-23) and the Phase 8 update (2026-12-25) from a separate demo repository; see `docs/PUBLIC_RELEASE.md`. Kept as the runbook for future refreshes.

Nothing in this directory deploys anything by itself. It describes what the owner does **after** approving
`docs/PUBLICATION_PACKET.md`. Provider facts and limits: `docs/DEPLOYMENT_OPTIONS.md` (re-read them on the day).

## Cost and limits

* Zero mandatory cost on GitHub Pages (Free plan, public repository) or a Cloudflare free plan. No payment detail is needed; **do not add one.**
* The site is 11 files, 2.4 MB (≈ 605 KB over the wire on a first visit); well inside the documented size and file-count limits. No backend, no API key, no database.
* Spending limit: none required because nothing metered is used. If a provider ever asks for a card to continue, stop and treat the site as unavailable.

## Before publishing (owner checklist)

1. Read `docs/PUBLICATION_PACKET.md`; approve or amend the data list, the held-back list and the notices, in writing.
2. Decide the destination (recommended: a **dedicated public repository** that contains only the approved bundle and its manifest, so the development repository does not have to become public) and the visible name of the site.
3. Add the removal/contact line the notices page refers to (the packet marks where).
4. Rebuild locally and confirm the hashes match the packet: `.venv/bin/python scripts/phase7_bundle.py` (this also re-runs every hygiene check), then compare `data/local/publication/BUNDLE.json` with the packet.

## Publishing (after approval; not done here)

1. In the publication repository: copy `data/local/publication/bundle/` to `site/`, copy `BUNDLE.json` next to it, copy `deploy/static/verify_bundle.py` to `tools/`, add `deploy/static/github-pages.workflow.example.yml` as `.github/workflows/pages.yml` with the action versions pinned to reviewed commit SHAs.
2. Enable Pages with source "GitHub Actions", run the workflow by hand. It refuses to deploy unless `site/` equals the approved manifest.
3. The site uses a relative base, so it works at `https://<owner>.github.io/<repo>/` without changes.

## Health check (static: there is no server to be "healthy")

* `GET <site>/data/manifest.json` returns 200 and its `version` / `fingerprint_sha256` equal the packet.
* The page loads, shows "Snapshot search · snapshot-v1-…", and a query returns results. The browser verifies every data file's SHA-256 before using it; a corrupted or missing file produces an error, never other data.
* `python3 tools/verify_bundle.py site BUNDLE.json` passes in CI before every deploy.

## Rollback and removal

* **Rollback:** re-run the workflow from the previous approved commit (the previous `site/` + `BUNDLE.json`).
* **Removal of an excerpt** (rights holder request or owner decision): add its section/document to `HELD_SECTIONS` / `HELD_DOCUMENTS` in `src/contextforge/publication.py`, rebuild (`scripts/phase7_bundle.py`), re-approve the new packet, redeploy. The fingerprint and version change.
* **Take the site down:** disable Pages (or delete the publication repository). Browser caches may keep an old copy until they expire; assets are content-hashed and the manifest is served with `no-cache` by hosts that honour it (GitHub Pages sets its own cache headers: not controllable here).

## Planned outside-network validation (to run after publishing, from a different network)

Record for each: date, network, device, exact URL, result.

1. Open the exact URL; confirm the snapshot label, version, commit times and build time.
2. Run at least ten new queries (not the example chips); confirm results, highlighting, provenance links, and that links open the pinned upstream file.
3. Try a no-result query, filters, "Inspect ranking", keyboard-only use, a phone, light and dark themes.
4. Block the data file in the browser's developer tools (or use a offline/blocked-network profile) and confirm the error state appears rather than results.
5. Confirm no request leaves the site's own origin (network panel).
6. Re-check after 24 hours and after a week; note any provider-side change.

## What is NOT claimed

No uptime, no freshness beyond the snapshot, no live synchronization, no permission verification, no semantic/hybrid ranking on the static site, and no production-readiness statement.
