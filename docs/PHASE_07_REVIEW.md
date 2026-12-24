# Phase 7 independent review (Codex)

Date: 2026-12-23 local. **Local implementation accepted subject to a final real-browser
rerun of the revised static release. External publication remains explicitly unapproved.**
HEAD remains the authorized Phase 6 baseline, `fda4c3b`. No commit, push,
external deployment, cloud account, or payment was made by this review.

## Independently observed

- Re-parsed cached, pinned Git source snapshots and checked Git blob hashes, then compared
  every published section against the reconstructed source: all 1,198 section text, titles,
  source URLs, anchors, parts and indices matched, together with the document repo, path,
  blob SHA, parent identity and page title. The seven held sections remained excluded.
- Original and revised bundle passed the SHA-256 file manifest verifier. The export
  records and the browser dev-evaluation artifact are byte-for-byte unchanged by the fixes.
  Frozen evaluation files were unchanged.
- Corrected stale results following a failed or superseded query, cancelled prior effects
  including when clearing the query, and added regression coverage. Added explicit
  pending feedback. A stale or failed request does not display old results.
- Hardened deployment verification against symlinks, duplicate entries, incorrect counts
  and missing hygiene status. Restricted reserved example-email matching to exact domains
  (not suffix lookalikes), with a regression test.
- Replaced unsupported attribution of the OpenSearch trademark to AWS with the generic
  owners/no-affiliation notice; updated packet and host logging caveat.
- Ruff, format, mypy, frontend lint and both type checks pass. 722 Python unit tests and
  354 frontend tests passed after review edits; four focused real-stack publication
  integration tests passed in the independent review. Claude reported 381 integration
  tests, not independently rerun in full. Both production builds passed in the original
  independent review; revised static build passed again.
- Reviewed Claude's desktop/mobile screenshots. Original candidate had 67/67 real-browser
  checks reported by Claude. The independent rerun attempted Chrome, which aborted at
  launch (SIGABRT/EPERM before a page loaded); it did not establish new browser results.
  The same full browser gate must run from the owner's Claude terminal before release.

## Revised release

`data/local/publication/BUNDLE.json` SHA-256:
`aa146323fd0a4990ca0250eb117379ca6bd4cd580dea70bed4c0a48bb01faf49`.
11 files, 2,402,431 bytes, 1,198 sections from 160 pages. Fingerprint and snapshot
version remain unchanged; docs/index/evaluation unchanged. The packet identifies all
revised file hashes, and the revised bundle passes the verifier.

## Next

From the existing Claude Code session, run the final static Chrome smoke gate against
the already rebuilt production output and confirm the exact bundle manifest. Preserve
corpus, earlier measurements and frozen evidence; record any failures honestly.
Do not push, commit or deploy until the owner approves. The browser experience is
real arbitrary-query BM25F over a pinned snapshot, not live ingestion or a publicly
hosted verified hybrid engine. Recommend a dedicated GitHub Pages demo repository,
with withheld data excluded, noindex retained, repository issues as removal contact,
and no payment details. Publication requires owner's explicit approval of the
revised packet; source-code licence/visibility is a separate owner decision.
