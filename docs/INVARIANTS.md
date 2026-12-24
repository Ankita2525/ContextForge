# Verified retrieval invariants and race tests

Definitions: the authority is PostgreSQL plus the controlled source simulator. A request has a server-resolved principal and permitted corpus. Each source record has monotonic local version_seq, is either active or tombstoned, and has a current access policy. The index may lag behind. Verification reads a consistent authority snapshot at a recorded time.

| ID | Invariant | Verification scenario |
|---|---|---|
| I1 | Every returned hit belongs to the principal's authorized corpus; public principals can retrieve only active public records. | Forge corpus header/body; cross-tenant query; public request against restricted data. |
| I2 | Every returned snippet is from the matching authority version, authorized and active at the recorded verification snapshot. | Index stale version; changed content; stale ACL. |
| I3 | If revocation commits before the request's verification snapshot, the document is suppressed despite index lag. | Revoke principal or group membership between candidate fetch and verification. |
| I4 | A committed deletion before verification suppresses the record; older events cannot resurrect it. | Delete before verification, then replay old upsert. |
| I5 | Duplicate/reordered events converge to the latest accepted source version/tombstone under defined source semantics. Same version with different hashes is a conflict, not silently accepted. | Property-based event permutation, duplicate and crash/retry tests. |
| I6 | Online retrieval fails closed when required authority verification is unavailable. No restricted or unverified live snippets are returned. | Postgres unavailable or verification deadline exceeded. |
| I7 | MVP uses no result cache; any future cache must isolate principal, corpus and ACL/version epochs, and undergo revocation tests. | Two principals query same content. |
| I8 | Denied and missing documents share the same externally visible response semantics; no suppressed counts, titles, snippets, IDs or credential data exposed. | Compare response shapes and status; inspect redacted logs. Timing measurements are diagnostic, not a guaranteed indistinguishability claim. |

## Additional races and operational checks

- Revocation after verification but before response: record verified_at and document the narrow window; do not claim authorization continuously through delivery.
- Concurrent worker claims and retry after index write before outbox ack: confirm the conflict handling and final version/hash.
- Deletion followed by tombstone expiry in the search engine: persist authority tombstones and prevent stale event application at the authority plus final verification.
- Missing index projection: report applicable freshness/coverage metrics, recover via replay/reconciliation.
- Rebuild/reindex with concurrent events: validate watermark/snapshot/replay before alias swap, compare counts and hashes, confirm rollback.
- Source itself revokes/deletes private data before its sync: do not claim immediate source-system enforcement. Define the max observed source-sync lag, use direct checks when authorized and feasible, and exclude unsupported guarantees.
- Incomplete source listing, transient network failures or rate-limit: checkpoint unchanged; no mass deletions from incomplete snapshots.

Add named regression tests for these invariants and races as features land. Zero observed violations in a finite test set supports only the tested conditions.

## Phase 4 evidence

The named invariant-to-test matrix (I1-I8, plus the additional races) with observed case counts is in `docs/PHASE_04_REPORT.md`. Results are reported as "zero observed violations in N tested scenarios"; none of these tests is a proof of security.
