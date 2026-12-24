# Independent Phase 6 review — 2026-12-23

**Gate: HOLD.** Phase 6 is implemented and produces valuable measured evidence, but its public-profile isolation contract is not yet satisfied. Do not commit the Phase 6 baseline, publish, or start Phase 7 until the targeted corrections are independently reviewed. HEAD remains the authorized Phase 5 baseline `9a07cb2`.

## Evidence worth preserving

Reviewed the existing recorded artifacts directly; these experiments were run by Claude, not independently repeated in this review.

- Both post-fix topologies report all 13 declared load targets passed. The retained pre-fix single-node run passed 12/13 (hybrid c=16 success 92.62%). Post-fix c=16 hybrid goodput is 54.68 successful requests/s on one node and 52.29 on three, both with 100% success in those bounded runs. The cluster is resilience evidence, not a speedup.
- Graceful primary-node stop: 5,363/5,363 successful requests; SIGKILL: 5,331/5,331. Primary promotion and recovery are recorded, with green health 10.34 and 11.54 seconds after restart. These are two local same-machine experiments, not whole-system HA.
- Authority loss: the artifact records 806 HTTP 503 failures and zero successful responses during its measured outage period. Preserve the fail-closed semantics and the exact timing definitions.
- Backup/restore fingerprints match; the public profile has 1,205 documentation-section records. Frozen evaluation artifacts are unchanged relative to HEAD, and the report does not overstate hybrid superiority. Do not re-freeze to hide a regression.

## Blocking findings — directly reproduced

### B1. The physical index verifier checks a filtered view, not the physical index (high)

`profile.py:verify_public_index` resolves a single target but passes the alias to count. In a real disposable OpenSearch index containing an approved documentation record and a synthetic issue, a filtered alias showed only one record while the actual index contained two. Verification incorrectly returned `[]`. It also incorrectly approved an unallowlisted documentation record and a record marked local-only/unreviewed. The field set omits access model, ACL, source allowlist and rights.

Reject alias filters/routing and inspect the actual resolved physical target, not an alias. Validate all required fields (including missing fields); reject partial shard results. Require an expected public index identity and validate that the configured OpenSearch endpoints refer to the same intended cluster and serving target (do not assume the first/round-robin node represents all configured nodes). Preserve node-failover behavior without silently admitting a different cluster. Explicitly distinguish local tests from public deployment.

Regression: `tests/integration/test_phase6_review.py` — first three cases. Existing positive fixtures use `example/docs` by default; correct fixtures to use actual allowlisted test source metadata rather than weakening checks.

### B2. Online public serving continues after profile validity fails (high)

A real locked disposable authority initially served an approved synthetic documentation fixture; after app startup, the test introduced an unreviewed synthetic record and projected it with the real worker. Readiness returned a generic 503 but the public BM25 search and Context routes still returned HTTP 200 with the record. Tests also exercise all three retrieval modes and both public endpoints. The authority snapshot currently checks access and candidate identity, not the stricter public-profile eligibility policy.

Enforce the eligibility predicate and approved source/rights on authoritative records in the same verification snapshot before snippets, ranking/fusion, pagination and evidence construction. The dev public and synthetic sandbox paths must keep their existing behavior. Apply the public-profile policy to the CLI search/context paths and relevant sources/readiness responses too. Fail closed with generic error or suppress ineligible results without exposing content, scores, counts, or provenance. A known profile failure must not be represented as healthy. Define the verification boundary honestly; do not promise resistance to a malicious DB superuser, global timing indistinguishability, or instant source-side updates.

Regression: `tests/integration/test_phase6_review.py::test_running_public_api_does_not_serve_ineligible_data_after_startup` — six parametrized mode/endpoint cases. Preserve the authority-loss 503 and all Phase 4 invariants.

### B3. The authority lockdown and build accept invalid state (high)

`LOCKDOWN_SQL` accepts documentation with unreviewed rights in a locked database. Reproduced that normal RecordStore write against PostgreSQL. `build_public_from` checks only the exact list `["no_profile_lock"]`; after dropping the profile CHECK on a disposable target, a build writes records instead of refusing the invalid target. Source selection also omits rights; post-write checks are too late. The profile verifier checks the count of lock rows and name of one constraint, not the actual lock value, required sync constraints or enabled enforcement triggers. `profile init` prints locked true and exits 0 even when verification returns problems. CLI `_public_guard` checks only authority for guarded index operations.

Enforce required rights and allowlisted sync metadata at the write boundary. Verify constraints/triggers/schema and lock state, and the content eligibility predicate, robustly in the intended database. Reject every pre-existing target violation before build writes; select only eligible, reviewed sources in a consistent read-only source snapshot, and make the copy atomic if a refusal or invariant failure occurs. Ensure identity/provenance consistency across source key, source ID, repo metadata and canonical pinned-source URL; a string does not itself prove licensing. Refuse incomplete/noncompliant init/build operations with nonzero exit; verify target index for read/mutate operations, allowing explicit isolated bootstrap of a missing designated index only. No arbitrary destructive reset and no changes to dev data. Add tests for missing/disabled or wrong guards, rights, malformed source metadata, unapproved source copies, wrong target and partial failure. Existing fixtures must be corrected to represent internally consistent allowlisted synthetic docs.

Regression: `test_locked_authority_rejects_unreviewed_rights`, `test_build_refuses_noncompliant_target_before_writing` in the independent integration file.

### B4. Effective configuration can differ from validated configuration (high)

All three unit cases reproduced. `opensearch_urls` skips the single URL validator: a credential-bearing URL is accepted and the dummy secret appears in `Settings.redacted()`; an FTP URL is accepted. PostgreSQL URI path/port are checked with urlsplit, but libpq accepts query overrides. The synthetic DSN with path `/cf_public`, port 25432 and query `?dbname=contextforge&port=15432` passes config, while psycopg parses its effective destination as `contextforge:15432`. No connection to that effective destination was made for this test.

Validate every URL (scheme/host/port, no embedded credentials, no ambiguous forms), using the same canonical validator for singleton/list, and ensure redacted config cannot emit credentials. Validate the actual libpq destination, including overrides, multi-host/hostaddr, service and default/environment-dependent parameters: either strictly constrain allowed DSN syntax or prove effective identity. Refuse contradictory/ambiguous settings and compare effective source/target identities plus server-side identity when needed. Keep legitimate local multi-node configuration working. Never log raw DSNs, URL userinfo, or exceptions containing credentials.

Regression: `tests/unit/test_phase6_review.py` (three cases).

## Measurement and test corrections

- The report's 59–63% overload refusal range is too narrow across all modes: at c=32 actual post-fix 429 rates (BM25, vector, hybrid, Context) are **63.1%, 65.6%, 68.8%, 59.4%** single; **63.5%, 66.2%, 66.9%, 60.3%** cluster. Correct the report; preserve raw artifacts and state that success latency omits refused requests.
- Admission test `test_a_client_at_exactly_the_admission_limit_is_never_refused_by_a_slot_awaiting_teardown` inherits an ambient SOCKS proxy and errors before any request in this executor. It passed independently when run with only proxy variables omitted from the local test subprocess. Set `trust_env=False` on this strictly loopback test client; keep the 960-request assertion and do not disable environment trust globally.
- Re-measure affected public-profile paths on the isolated cluster/single node after the policy changes. Keep old benchmark artifacts, record new ones with a clear revision label, rerun the declared SLOs and node/authority fault gates to establish the corrected implementation's performance. Do not silently reuse old latency or fault evidence as proof of new code.

## Independent verification

- Ruff check, format, strict mypy and the frontend check/build passed.
- Existing unit suite: 575 passed, one environment-dependent local HTTP test failed; the latter passed separately with proxy variables removed only for the local test subprocess. No underlying assertion was weakened.
- New independent unit cases: 3 failing. Existing focused Phase 6 public-profile integration cases: 10/10 pass; new independent integration cases: 11 failing against real PostgreSQL/OpenSearch (synthetic fixtures and disposable test data). All six online mode/endpoint cases returned the synthetic unapproved marker. These are desired failing regressions for the implementation lead to fix, not reasons to delete tests. No real private or unreviewed source content was exposed in this experiment.
- The first full integration rerun used my incorrect keyword-form test DSN instead of the URI required by Settings, so its result (200 passed, 47 failed, 54 errors) is invalid as a full-suite verification. Corrected the launcher and repeated the focused 21-case public-profile suite successfully as described above. A complete clean rerun with the proper URI remains a closure requirement.
- Development reconcile --no-repair reports clean; original frozen files unchanged; no paid services, push or deployment. No production-readiness or public-link claim until the public publication and deployment gate is actually complete.
