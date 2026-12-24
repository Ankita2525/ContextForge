# Refreshing the published snapshot (owner procedure)

The published site is a **fixed snapshot**. Nothing updates it automatically, and nothing is ever fetched from an upstream source when someone searches. A refresh is a deliberate, reviewed, local procedure followed by a new approval and a redeploy. Run these steps on the development machine; they use only commands that already exist in the project.

## 0. When to refresh

* A scheduled review (owner's choice), an upstream correction you want to show, or a rights/removal request (then go straight to "Removal" below).
* Not for "freshness theatre": a snapshot is honest only because it states its commit and time.

## 1. Choose and review the new upstream revision

1. Pick a new **full 40-hex commit** for a documentation source; branch names are refused by the connector.
2. Edit the source's entry in `src/contextforge/sources.py` (`commit`, and, if the licence file changed, `license_blob_sha` / `notice_blob_sha` **after reading the new licence yourself**). The connector refuses to ingest when the licence blob at the pinned commit differs from the reviewed one, so a silently changed licence cannot slip in.
3. Replace the committed licence/NOTICE texts under `publication/notices/` if they changed; `publication export` re-hashes them against the pinned blob SHAs and refuses to run otherwise.
4. Re-read the changed pages for the hold list (`HELD_DOCUMENTS` / `HELD_SECTIONS` in `src/contextforge/publication.py`): new sponsor/promotional pages, third-party quotations, new personal names.

## 2. Ingest into the development authority (network access only here)

```bash
uv run contextforge ingest git-docs --repo fastapi/fastapi --download --dry-run     # extract and report; writes nothing
uv run contextforge ingest git-docs --repo fastapi/fastapi --download               # versioned upsert
```

* Records are versioned: same content = duplicate, newer commit time = new version, an **older** snapshot cannot overwrite newer state.
* **Failures:** a download/verification failure aborts that source and leaves the previous records untouched; nothing partial is published because publication reads the authority, not the download.
* **Deletions upstream:** by default records absent from the new snapshot are only counted. To retire them, re-run with `--reconcile-deletions` (optionally `--max-delete-fraction`, default 0.25, as a guard against a truncated download). It tombstones only when the snapshot is complete, strictly newer, verified, and the page of each absent record was readable. Tombstoned records are excluded from the export, so a deleted upstream page disappears from the next snapshot.

## 3. Reconcile the development index (optional for the static site)

The static site does not use OpenSearch. If you also use the local stack: `uv run contextforge worker drain`, then `uv run contextforge reconcile --no-repair` must report no findings. The frozen evaluation files must be unchanged (`eval identity`); a refresh changes the *corpus*, so frozen benchmark numbers describe the **old** corpus and must not be re-labelled.

## 4. Export, build and review

```bash
.venv/bin/python scripts/phase7_bundle.py
```

This exports the publishable sections (deterministically), regenerates the evidence summary, builds the versioned data, **independently re-verifies** it (the shipped index is re-derived from the shipped text and compared byte for byte), builds the site and scans every file. It writes `data/local/publication/BUNDLE.json` (version, fingerprint, every file's SHA-256) and exits non-zero on any problem. If the export stops with "one repository has two snapshot commit times", the refresh is incomplete (some pages are still at the old commit, usually because deletions were not reconciled or an ingest failed): finish step 2 first; the exporter refuses to publish a mixed snapshot. A new corpus gets a new `snapshot-v1-<fingerprint>` version; the browser metrics in the Evidence page must be regenerated and are labelled with that version (`scripts/phase7_eval_browser.py`, dev split only; the held-out split is one-shot and is not reused).

## 5. Approve and deploy

Update `docs/PUBLICATION_PACKET.md` (hashes, counts, changed pages, new holds), have it approved, then follow `deploy/static/README.md`. The deploy workflow refuses to publish bytes that differ from the approved manifest.

## Removal (a rights-holder request or an owner decision)

1. Add the section/document to the hold lists with the reason; rebuild (step 4); approve; redeploy. The version and fingerprint change.
2. Previous versions remain in the publication repository's history; if an excerpt must also be purged from history, that is a repository operation outside this project and must be done by the owner.
3. Search-engine and browser caches are outside the project's control.

## What is never done

No scraping at query time, no scheduled fetching, no keep-alive traffic, no automatic publication, no use of a token or private source.
