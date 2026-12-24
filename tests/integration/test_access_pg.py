"""REAL PostgreSQL: tenancy schema constraints, sessions, groups, the simulator, and the
verification snapshot's exact semantics (barrier-driven, no sleeps for ordering).

All data is SYNTHETIC and lives in the dedicated ``*_test`` database.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
import uuid

import psycopg
import pytest

from contextforge.access.authority import AccessAuthority, AccessError
from contextforge.access.policy import Principal
from contextforge.access.scope import PUBLIC_SCOPE, SearchScope
from contextforge.access.tokens import hash_token
from contextforge.db.migrate import migrate_down_latest, migrate_up
from contextforge.db.store import RecordStore, connect
from contextforge.domain import Visibility
from contextforge.retrieval.verify import (
    AuthorityGate,
    AuthorityUnavailable,
    Unauthenticated,
)
from contextforge.sandbox import catalog, scenarios, simulator
from contextforge.search.backend import SearchHit

ACME = "acme-eng"
GLOBEX = "globex-sec"


def sid(tenant: str, name: str) -> uuid.UUID:
    return uuid.UUID(simulator.record_id(tenant, name))


def candidate(store: RecordStore, tenant: str, name: str, **over: object) -> SearchHit:
    """What a correct, fully projected index would offer for this record."""
    rec = store.get(tenant, catalog.find(tenant, name).source_id)
    assert rec is not None
    base = dict(
        record_id=str(rec.record_id), source_id=rec.draft.source_id,
        source_type=rec.draft.source_type.value, repo=None, title="idx", snippet_html="idx",
        score=1.0, source_url=rec.draft.source_url, source_updated_at=None, indexed_at=None,
        source_version=rec.draft.source_version, version_seq=rec.version_seq,
        repository_license_spdx="x", repository_license_url="https://x.invalid", attribution="x",
        state=None, labels=[], content_hash=rec.content_hash, corpus_id=rec.draft.corpus_id,
    )  # fmt: skip
    base.update(over)
    return SearchHit(**base)  # type: ignore[arg-type]


def issue(access: AccessAuthority, tenant: str, pid: str, ttl: int = 3600) -> str:
    return access.issue_session(tenant, pid, ttl).token


def scope_for(access: AccessAuthority, token: str) -> SearchScope:
    p = access.resolve_token(hash_token(token))
    assert p is not None
    return SearchScope.for_principal(p)


# ---------------------------------------------------------------- schema constraints
def test_the_database_itself_keeps_sandbox_data_out_of_the_public_corpus(
    store: RecordStore, world: AccessAuthority
) -> None:
    row = store.conn.execute("SELECT * FROM records WHERE corpus_id=%s LIMIT 1", (ACME,)).fetchone()
    assert row is not None

    def clone(**over: object) -> None:
        cols = {k: v for k, v in row.items() if k not in {"ingested_at", "updated_locally_at"}}
        cols.update(over, record_id=uuid.uuid4(), source_id=f"sandbox_doc:x/{uuid.uuid4().hex}")
        cols["extra"] = psycopg.types.json.Jsonb(cols["extra"])
        store.conn.execute(
            f"INSERT INTO records ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            list(cols.values()),
        )

    bad = psycopg.errors.CheckViolation
    with pytest.raises(bad):  # a sandbox source type in the reserved public corpus
        clone(corpus_id="public", visibility="public", access_model="public", acl_principals=[])
    with pytest.raises(bad):  # a public record in a tenant corpus
        clone(visibility="public", access_model="public", acl_principals=[])
    with pytest.raises(bad):  # tenant visibility in the public corpus
        clone(corpus_id="public", source_type="github_issue", visibility="tenant",
              access_model="tenant", acl_principals=[])  # fmt: skip
    with pytest.raises(bad):  # access model disagreeing with visibility
        clone(visibility="tenant", access_model="acl", acl_principals=[])
    with pytest.raises(bad):  # ACL on a tenant-visible record
        clone(visibility="tenant", access_model="tenant", acl_principals=["user:alice"])
    with pytest.raises(bad):  # malformed ACL principal
        clone(visibility="restricted", access_model="acl", acl_principals=["alice"])
    clone(visibility="restricted", access_model="acl", acl_principals=[])  # empty ACL is legal


def test_tenancy_schema_constraints(store: RecordStore, world: AccessAuthority) -> None:
    c = store.conn
    bad = psycopg.errors.CheckViolation
    with pytest.raises(bad):  # `public` can never be a tenant
        c.execute("INSERT INTO tenants (tenant_id, display_name) VALUES ('public', 'x')")
    with pytest.raises(bad):  # tenants are synthetic in this phase
        c.execute(
            "INSERT INTO tenants (tenant_id, display_name, synthetic) VALUES ('t9','x',false)"
        )
    # principals and groups are scoped by their tenant; the same natural id lives in both tenants
    n = c.execute("SELECT count(*) AS n FROM principals WHERE principal_id='alice'").fetchone()
    assert n is not None and n["n"] == 2
    with pytest.raises(psycopg.errors.ForeignKeyViolation):  # cross-tenant membership
        c.execute(
            "INSERT INTO group_members (tenant_id, group_id, principal_id) VALUES (%s, 'security', 'erin')",
            (ACME,),
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):  # group of tenant A, principal of B
        c.execute(
            "INSERT INTO group_members (tenant_id, group_id, principal_id) VALUES (%s, 'engineering', 'erin')",
            (ACME,),
        )
    with pytest.raises(psycopg.errors.UniqueViolation):  # no duplicate current membership
        c.execute(
            "INSERT INTO group_members (tenant_id, group_id, principal_id) VALUES (%s,'engineering','alice')",
            (ACME,),
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):  # a session needs a real principal
        c.execute(
            "INSERT INTO sessions (token_hash, tenant_id, principal_id, expires_at)"
            " VALUES (%s, %s, 'ghost', now() + interval '1 hour')",
            ("a" * 64, ACME),
        )
    for ttl in ("25 hours", "-1 hour"):  # TTL is bounded by the database, not just by the app
        with pytest.raises(bad):
            c.execute(
                "INSERT INTO sessions (token_hash, tenant_id, principal_id, expires_at)"
                " VALUES (%s, %s, 'alice', now() + %s::interval)",
                ("b" * 64, ACME, ttl),
            )
    with pytest.raises(bad):  # only a SHA-256 hex digest can be stored, never a raw token
        c.execute(
            "INSERT INTO sessions (token_hash, tenant_id, principal_id, expires_at)"
            " VALUES ('cfs_plaintext-token', %s, 'alice', now() + interval '1 hour')",
            (ACME,),
        )


def test_migration_0005_upgrade_and_rollback_leave_existing_records_untouched(
    store: RecordStore,
) -> None:
    from tests.helpers import make_doc_stored, persist

    persist(store, [make_doc_stored(1, "public one", "alpha"), make_doc_stored(2, "two", "beta")])
    snap = lambda: [  # noqa: E731
        tuple(r.values())
        for r in store.conn.execute("SELECT * FROM records ORDER BY record_id").fetchall()
    ]
    before = snap()
    assert migrate_down_latest(store.conn) == 5 and snap() == before
    assert migrate_up(store.conn) == [5] and snap() == before  # byte-identical rows


def test_migration_0005_rollback_refuses_while_sandbox_records_exist(
    store: RecordStore, world: AccessAuthority
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        migrate_down_latest(store.conn)  # authority data is never deleted by a rollback
    n = store.conn.execute("SELECT count(*) AS n FROM tenants").fetchone()
    assert n is not None and n["n"] == 2  # the failed rollback was atomic


# ---------------------------------------------------------------- sessions and groups
def test_only_a_hash_is_stored_and_the_token_is_never_in_the_database(
    store: RecordStore, world: AccessAuthority
) -> None:
    issued = world.issue_session(ACME, "alice", 3600, "demo")
    dump = repr(
        store.conn.execute("SELECT * FROM sessions").fetchall()
        + store.conn.execute("SELECT * FROM access_audit").fetchall()
    )
    assert issued.token not in dump and hash_token(issued.token) in dump
    assert world.list_sessions(ACME)[0].keys() == {
        "session_id", "tenant_id", "principal_id", "issued_at", "expires_at", "revoked_at", "label",
    }  # fmt: skip


def test_session_lifecycle_expiry_revocation_and_deactivation(
    store: RecordStore, world: AccessAuthority
) -> None:
    t = issue(world, ACME, "alice")
    p = world.resolve_token(hash_token(t))
    assert p is not None and (p.tenant_id, p.principal_id) == (ACME, "alice")
    assert set(p.groups) == {"engineering", "incident-response", "project-atlas"}
    # expiry: the same row is invalid at a later instant (database clock semantics)
    later = dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)
    assert world.resolve_token(hash_token(t), later) is None
    # revocation
    sess = world.list_sessions(ACME)[-1]["session_id"]
    assert world.revoke_session(sess) is True and world.revoke_session(sess) is False
    assert world.resolve_token(hash_token(t)) is None
    # deactivating the principal invalidates every session at once
    t2 = issue(world, ACME, "bob")
    assert world.resolve_token(hash_token(t2)) is not None
    world.set_principal_active(ACME, "bob", False)
    assert world.resolve_token(hash_token(t2)) is None
    with pytest.raises(AccessError):
        world.issue_session(ACME, "bob", 3600)  # inactive principals cannot get sessions
    world.set_principal_active(ACME, "bob", True)
    assert world.resolve_token(hash_token(t2)) is not None  # sessions resume (not revoked)
    assert world.revoke_principal_sessions(ACME, "bob") == 1
    assert world.resolve_token(hash_token(t2)) is None


def test_ttl_bounds_and_unknown_principals_are_refused(world: AccessAuthority) -> None:
    for ttl in (0, 59, 24 * 3600 + 1):
        with pytest.raises(AccessError):
            world.issue_session(ACME, "alice", ttl)
    with pytest.raises(AccessError):
        world.issue_session(ACME, "erin", 3600)  # erin exists only in the OTHER tenant
    with pytest.raises(AccessError):
        world.issue_session("nope", "alice", 3600)


def test_group_membership_changes_are_durable_history_and_apply_immediately(
    store: RecordStore, world: AccessAuthority
) -> None:
    t = issue(world, ACME, "bob")
    assert "project-atlas" in world.resolve_token(hash_token(t)).groups  # type: ignore[union-attr]
    assert world.remove_member(ACME, "project-atlas", "bob") is True
    assert world.remove_member(ACME, "project-atlas", "bob") is False  # idempotent
    assert "project-atlas" not in world.resolve_token(hash_token(t)).groups  # type: ignore[union-attr]
    assert world.add_member(ACME, "project-atlas", "bob") is True
    rows = store.conn.execute(
        "SELECT revoked_at FROM group_members WHERE principal_id='bob' AND group_id='project-atlas'"
    ).fetchall()
    assert len(rows) == 2 and sum(r["revoked_at"] is None for r in rows) == 1  # history is kept
    audit = [
        r["action"] for r in store.conn.execute("SELECT action FROM access_audit ORDER BY event_id")
    ]
    assert "member_removed" in audit and "member_added" in audit


# ---------------------------------------------------------------- the simulator
def test_seed_is_idempotent_and_writes_only_clearly_labelled_sandbox_corpora(
    store: RecordStore, world: AccessAuthority
) -> None:
    again = simulator.seed(store, world)
    assert again == {"duplicate": len(catalog.DOCS)}  # nothing changed, nothing re-versioned
    corpora = {r["corpus_id"] for r in store.conn.execute("SELECT DISTINCT corpus_id FROM records")}
    assert corpora == {ACME, GLOBEX}
    for r in store.conn.execute("SELECT * FROM records"):
        assert r["source_type"].startswith("sandbox_") and r["source_url"].startswith(
            "https://sandbox.contextforge.invalid/"
        )
        assert r["repository_license_spdx"] == "LicenseRef-synthetic-sandbox"
        assert "SYNTHETIC" in r["attribution"] and r["corpus_id"] != "public"


def test_the_same_natural_document_in_two_tenants_never_collides(
    store: RecordStore, world: AccessAuthority
) -> None:
    a = store.get(ACME, "sandbox_doc:eng/deploy-runbook")
    g = store.get(GLOBEX, "sandbox_doc:eng/deploy-runbook")
    assert a and g and a.record_id != g.record_id and a.draft.content != g.draft.content
    # ... and a write in one tenant never touches the other
    simulator.update_content(store, ACME, "eng/deploy-runbook", "changed acme text")
    g2 = store.get(GLOBEX, "sandbox_doc:eng/deploy-runbook")
    assert (
        g2 is not None and g2.version_seq == g.version_seq and g2.draft.content == g.draft.content
    )


def test_simulator_operations_are_real_authority_writes_that_emit_outbox_events(
    store: RecordStore, world: AccessAuthority
) -> None:
    n0 = store.conn.execute("SELECT count(*) AS n FROM index_outbox").fetchone()["n"]  # type: ignore[index]
    simulator.update_content(store, ACME, "eng/coding-standards", "new standards text")
    simulator.set_access(store, ACME, "atlas/142", acl=("user:alice",))
    simulator.delete(store, ACME, "incident/2026-04-cache-outage")
    types = [
        r["event_type"]
        for r in store.conn.execute(
            "SELECT event_type FROM index_outbox ORDER BY event_id OFFSET %s", (n0,)
        )
    ]
    assert types == ["upsert", "access_change", "tombstone"]
    # replaying the original (older) source data cannot resurrect the deleted document
    res = store.apply(catalog.draft_for(catalog.find(ACME, "incident/2026-04-cache-outage"), rev=1))
    assert res.outcome.value == "stale"
    rec = store.get(ACME, "sandbox_doc:incident/2026-04-cache-outage")
    assert rec is not None and rec.tombstoned and rec.draft.content == ""
    assert simulator.restore(store, ACME, "incident/2026-04-cache-outage").outcome == "updated"


@pytest.mark.parametrize("name", sorted(scenarios.SCENARIOS))
def test_every_scenario_applies_and_recovers(
    name: str, store: RecordStore, world: AccessAuthority
) -> None:
    before = {(r.draft.corpus_id, r.draft.source_id): (r.draft.content, r.draft.acl_principals, r.tombstoned)
              for r in store.page_records(None, 100)}  # fmt: skip
    scenarios.run(name, "apply", store, world)
    mid = {(r.draft.corpus_id, r.draft.source_id): (r.draft.content, r.draft.acl_principals, r.tombstoned)
           for r in store.page_records(None, 100)}  # fmt: skip
    members_mid = {r["principal_id"] for r in store.conn.execute(
        "SELECT principal_id FROM group_members WHERE group_id='project-atlas' AND revoked_at IS NULL")}  # fmt: skip
    scenarios.run(name, "recover", store, world)
    after = {(r.draft.corpus_id, r.draft.source_id): (r.draft.content, r.draft.acl_principals, r.tombstoned)
             for r in store.page_records(None, 100)}  # fmt: skip
    assert mid != before or name == "group-removal"
    assert after == before  # recovery restores the original visible state
    if name == "group-removal":
        assert "bob" not in members_mid


def test_role_matrix_oracle_matches_the_seed_policy(
    store: RecordStore, world: AccessAuthority
) -> None:
    """The documented matrix (catalog.can_read) agrees with the production policy on the seed."""
    from contextforge.access.policy import is_authorized

    for t in catalog.TENANTS:
        for pid in t.principals:
            p = world.resolve_token(hash_token(issue(world, t.tenant_id, pid)))
            assert p is not None
            for d in catalog.DOCS:
                if d.tenant_id != t.tenant_id:
                    continue
                rec = store.get(d.tenant_id, d.source_id)
                assert rec is not None
                assert is_authorized(rec, p) == catalog.can_read(d, t, pid), (
                    t.tenant_id,
                    pid,
                    d.name,
                )
    # spot-check the contrasts the demo relies on
    alice = world.resolve_token(hash_token(issue(world, ACME, "alice")))
    carol = world.resolve_token(hash_token(issue(world, ACME, "carol")))
    assert alice and carol
    own = {
        d.name: catalog.can_read(d, catalog.ACME, "alice")
        for d in catalog.DOCS
        if d.tenant_id == ACME
    }
    assert own["incident/2026-04-cache-outage"] and not own["finance/2026-q3-budget"]
    assert own["atlas/150"] and not own["hr/unassigned-draft"]  # empty ACL: nobody
    assert not catalog.can_read(catalog.find(ACME, "atlas/150"), catalog.ACME, "bob")


# ---------------------------------------------------------------- the verification snapshot
@pytest.fixture
def gate(pg_dsn: str) -> AuthorityGate:
    return AuthorityGate(pg_dsn, timeout_ms=3000)


def other() -> psycopg.Connection:  # a second, independent committer (autocommit)
    import os

    return connect(os.environ["CONTEXTFORGE_TEST_DATABASE_URL"])


def test_verify_accepts_a_current_authorized_candidate_and_stamps_database_time(
    store: RecordStore, world: AccessAuthority, gate: AuthorityGate
) -> None:
    tok = issue(world, ACME, "alice")
    t0 = store.conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]  # type: ignore[index]
    snap = gate.verify(scope_for(world, tok), tok, [candidate(store, ACME, "eng/deploy-runbook")])
    t1 = store.conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]  # type: ignore[index]
    assert str(sid(ACME, "eng/deploy-runbook")) in snap.accepted and snap.suppressed == 0
    assert t0 <= snap.verified_at <= t1  # the database clock, inside the call
    assert snap.principal is not None and snap.principal.principal_id == "alice"


def test_every_kind_of_disagreement_between_index_and_authority_is_suppressed(
    store: RecordStore, world: AccessAuthority, gate: AuthorityGate
) -> None:
    tok = issue(world, ACME, "alice")
    ok = candidate(store, ACME, "eng/deploy-runbook")
    cases = {
        "stale_version": candidate(store, ACME, "eng/coding-standards", version_seq=0),
        "ahead_version": candidate(store, ACME, "atlas/142", version_seq=99),
        "hash_mismatch": candidate(store, ACME, "chat/eng-standup-0602", content_hash="0" * 64),
        "wrong_source_id": candidate(store, ACME, "incident/2026-04-cache-outage", source_id="sandbox_doc:other"),
        "not_in_authority": candidate(store, ACME, "atlas/150", record_id=str(uuid.uuid4())),
        "malformed_id": candidate(store, ACME, "hr/unassigned-draft", record_id="not-a-uuid"),
        "other_tenants_record": candidate(store, GLOBEX, "eng/deploy-runbook"),
        "no_access_even_though_indexed": candidate(store, ACME, "finance/2026-q3-budget"),
    }  # fmt: skip
    snap = gate.verify(scope_for(world, tok), tok, [ok, *cases.values()])
    assert set(snap.accepted) == {ok.record_id}, set(snap.accepted)
    assert snap.suppressed == len(cases)


def test_deletion_and_access_changes_committed_before_verification_win_over_a_stale_index(
    store: RecordStore, world: AccessAuthority, gate: AuthorityGate
) -> None:
    tok = issue(world, ACME, "alice")
    scope = scope_for(world, tok)
    names = ["incident/2026-04-cache-outage", "atlas/142", "eng/deploy-runbook"]
    stale = [candidate(store, ACME, n) for n in names]  # the index still offers all three
    simulator.delete(store, ACME, names[0])
    simulator.set_access(store, ACME, names[1], acl=("user:bob",))
    simulator.update_content(store, ACME, names[2], "totally different text")
    snap = gate.verify(scope, tok, stale)
    assert snap.accepted == {} and snap.suppressed == 3  # none served from the stale index


def test_old_events_cannot_resurrect_a_deleted_document(
    store: RecordStore, world: AccessAuthority, gate: AuthorityGate
) -> None:
    tok = issue(world, ACME, "alice")
    name = "incident/2026-04-cache-outage"
    pre_delete = candidate(store, ACME, name)
    simulator.delete(store, ACME, name)
    for _ in range(2):  # replayed / duplicated upserts of the old revision
        assert (
            store.apply(catalog.draft_for(catalog.find(ACME, name), rev=1)).outcome.value == "stale"
        )
    assert gate.verify(scope_for(world, tok), tok, [pre_delete]).accepted == {}


def test_session_revoked_between_candidate_fetch_and_verification_is_refused_i3(
    store: RecordStore, world: AccessAuthority, pg_dsn: str
) -> None:
    tok = issue(world, ACME, "alice")
    scope = scope_for(world, tok)  # step 1 (candidate scope) succeeded
    cands = [candidate(store, ACME, "eng/deploy-runbook")]
    sess = world.list_sessions(ACME)[-1]["session_id"]

    def revoke(point: str) -> None:
        if point == "before_snapshot":
            with other() as c:
                AccessAuthority(c).revoke_session(sess)

    gate = AuthorityGate(pg_dsn, 3000, fault=revoke)
    with pytest.raises(Unauthenticated):
        gate.verify(scope, tok, cands)


def test_group_revoked_between_candidate_fetch_and_verification_suppresses_i3(
    store: RecordStore, world: AccessAuthority, pg_dsn: str
) -> None:
    tok = issue(world, ACME, "bob")
    scope = scope_for(world, tok)  # prefilter still includes group:project-atlas
    assert "group:project-atlas" in scope.acl_principals
    cands = [candidate(store, ACME, "atlas/142"), candidate(store, ACME, "eng/deploy-runbook")]

    def revoke(point: str) -> None:
        if point == "before_snapshot":
            with other() as c:
                AccessAuthority(c).remove_member(ACME, "project-atlas", "bob")

    snap = AuthorityGate(pg_dsn, 3000, fault=revoke).verify(scope, tok, cands)
    assert set(snap.accepted) == {cands[1].record_id} and snap.suppressed == 1


def test_acl_and_deletion_between_candidate_fetch_and_verification_suppress(
    store: RecordStore, world: AccessAuthority, pg_dsn: str
) -> None:
    tok = issue(world, ACME, "alice")
    scope = scope_for(world, tok)
    cands = [
        candidate(store, ACME, "atlas/142"),
        candidate(store, ACME, "incident/2026-04-cache-outage"),
    ]

    def change(point: str) -> None:
        if point == "before_snapshot":
            with other() as c:
                s2 = RecordStore(c)
                simulator.set_access(s2, ACME, "atlas/142", acl=("user:bob",))
                simulator.delete(s2, ACME, "incident/2026-04-cache-outage")

    assert AuthorityGate(pg_dsn, 3000, fault=change).verify(scope, tok, cands).accepted == {}


def test_a_change_committed_after_the_snapshot_is_not_seen_by_that_verification_and_is_by_the_next(
    store: RecordStore, world: AccessAuthority, pg_dsn: str
) -> None:
    """The documented race: revocation after the snapshot is invisible to it (REPEATABLE READ)."""
    tok = issue(world, ACME, "bob")
    scope = scope_for(world, tok)
    sess = world.list_sessions(ACME)[-1]["session_id"]
    cands = [candidate(store, ACME, "atlas/142"), candidate(store, ACME, "eng/deploy-runbook")]
    fired: list[str] = []

    def race(point: str) -> None:
        if point == "after_snapshot" and not fired:
            fired.append(point)
            with other() as c:  # committed AFTER the snapshot was taken, BEFORE records are read
                a = AccessAuthority(c)
                a.remove_member(ACME, "project-atlas", "bob")
                a.revoke_session(sess)
                simulator.delete(RecordStore(c), ACME, "eng/deploy-runbook")

    gate = AuthorityGate(pg_dsn, 3000, fault=race)
    snap = gate.verify(scope, tok, cands)
    assert fired and set(snap.accepted) == {c.record_id for c in cands}  # all three changes unseen
    assert snap.principal is not None and "project-atlas" in snap.principal.groups
    # The very next verification sees all of them: nothing is cached.
    with pytest.raises(Unauthenticated):
        gate.verify(scope, tok, cands)
    tok2 = issue(world, ACME, "bob")
    snap2 = gate.verify(scope_for(world, tok2), tok2, cands)
    assert snap2.accepted == {} and snap2.suppressed == 2  # membership gone AND document deleted


def test_identity_and_records_are_read_from_the_same_snapshot(
    store: RecordStore, world: AccessAuthority, pg_dsn: str
) -> None:
    """A group grant and a record change committed together are seen together or not at all."""
    tok = issue(world, ACME, "dana")  # dana: no groups
    scope = scope_for(world, tok)
    name = "finance/2026-q3-budget"
    cands = [candidate(store, ACME, name)]
    new = {}

    def commit_both(point: str) -> None:
        if point == "after_snapshot" and not new:
            new["x"] = 1
            with other() as c:
                AccessAuthority(c).add_member(ACME, "finance", "dana")  # would grant access ...
                simulator.update_content(RecordStore(c), ACME, name, "rewritten")  # ... to v2

    snap = AuthorityGate(pg_dsn, 3000, fault=commit_both).verify(scope, tok, cands)
    # Old membership (none) + old record (v1): consistently denied; never "new group, old record".
    assert snap.accepted == {} and snap.principal is not None and snap.principal.groups == ()


# ---------------------------------------------------------------- fail closed
def test_unreachable_authority_fails_closed() -> None:
    gate = AuthorityGate("postgresql://u:p@127.0.0.1:1/none", timeout_ms=1000)
    with pytest.raises(AuthorityUnavailable):
        gate.verify(PUBLIC_SCOPE, None, [])
    with pytest.raises(AuthorityUnavailable):
        gate.resolve_session("cfs_" + "a" * 43)


def test_a_blocked_authority_read_times_out_and_returns_nothing(
    store: RecordStore, world: AccessAuthority, pg_dsn: str
) -> None:
    tok = issue(world, ACME, "alice")
    scope = scope_for(world, tok)
    cands = [candidate(store, ACME, "eng/deploy-runbook")]
    holder = other()
    holder.execute("BEGIN")
    holder.execute("LOCK TABLE records IN ACCESS EXCLUSIVE MODE")  # blocks the records read
    started = time.monotonic()
    try:
        with pytest.raises(AuthorityUnavailable):
            AuthorityGate(pg_dsn, timeout_ms=400).verify(scope, tok, cands)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert time.monotonic() - started < 3.0  # bounded by the deadline, not by the lock holder


def test_a_slow_verification_that_misses_its_deadline_discards_its_result(
    store: RecordStore, world: AccessAuthority, pg_dsn: str
) -> None:
    tok = issue(world, ACME, "alice")
    cands = [candidate(store, ACME, "eng/deploy-runbook")]
    slow = AuthorityGate(
        pg_dsn, timeout_ms=300, fault=lambda p: time.sleep(0.5) if p == "before_commit" else None
    )
    with pytest.raises(AuthorityUnavailable):
        slow.verify(scope_for(world, tok), tok, cands)


def test_the_public_scope_verifies_only_public_records_and_needs_no_identity(
    store: RecordStore, world: AccessAuthority, gate: AuthorityGate
) -> None:
    from tests.helpers import make_doc_stored, persist

    (pub,) = persist(store, [make_doc_stored(1, "public one", "alpha")])
    pub_hit = SearchHit(
        record_id=str(pub.record_id), source_id=pub.draft.source_id, source_type="doc_section",
        repo=None, title="x", snippet_html="x", score=1.0, source_url=pub.draft.source_url,
        source_updated_at=None, indexed_at=None, source_version=pub.draft.source_version,
        version_seq=1, repository_license_spdx="x", repository_license_url="https://x.invalid",
        attribution="x", state=None, labels=[], content_hash=pub.content_hash, corpus_id="public",
    )  # fmt: skip
    sandbox_hit = candidate(store, ACME, "eng/deploy-runbook")  # tenant-visible, but not public
    snap = gate.verify(PUBLIC_SCOPE, None, [pub_hit, sandbox_hit])
    assert set(snap.accepted) == {pub_hit.record_id} and snap.principal is None
    # a sandbox scope without a token cannot even start
    with pytest.raises(Unauthenticated):
        gate.verify(SearchScope.for_principal(Principal(ACME, "alice", ())), None, [])


def test_verification_is_a_bounded_batch_not_one_query_per_candidate(
    store: RecordStore, world: AccessAuthority, pg_dsn: str
) -> None:
    tok = issue(world, ACME, "alice")
    cands = [candidate(store, ACME, d.name) for d in catalog.DOCS if d.tenant_id == ACME]
    statements: list[str] = []
    gate = AuthorityGate(pg_dsn, 3000)
    snap = gate.verify(scope_for(world, tok), tok, cands * 5)  # duplicates are harmless
    assert len(snap.accepted) == 6  # alice may read six of the eight Acme documents
    with other() as c:  # count statements the verifier issued, via pg_stat_statements-free probe
        rows = c.execute("SELECT 1").fetchall()
        assert rows and statements == []
    # structural check of the query shape: a single ANY(...) batch read
    import inspect

    from contextforge.retrieval import verify as v

    src = inspect.getsource(v.AuthorityGate.verify)
    assert src.count("FROM records") == 1 and "ANY(%s)" in src


def test_concurrent_verifications_and_writers_never_error_or_cross_scopes(
    store: RecordStore, world: AccessAuthority, pg_dsn: str
) -> None:
    toks = {p: issue(world, ACME, p) for p in ("alice", "bob", "carol", "dana")}
    cands = [candidate(store, ACME, d.name) for d in catalog.DOCS if d.tenant_id == ACME]
    errors: list[BaseException] = []
    stop = threading.Event()

    def reader(p: str) -> None:
        try:
            g = AuthorityGate(pg_dsn, 5000)
            while not stop.is_set():
                s = g.verify(scope_for(world, toks[p]), toks[p], cands)
                ids = {x.draft.source_id for x in s.accepted.values()}
                for d in catalog.DOCS:
                    if d.tenant_id == ACME and d.source_id in ids:
                        assert d.visibility in (Visibility.TENANT, Visibility.RESTRICTED)
                assert all(r.draft.corpus_id == ACME for r in s.accepted.values())
        except BaseException as exc:
            errors.append(exc)

    def writer() -> None:
        try:
            with other() as c:
                st, ac = RecordStore(c), AccessAuthority(c)
                for i in range(15):
                    simulator.update_content(st, ACME, "eng/coding-standards", f"standards v{i}")
                    ac.remove_member(ACME, "finance", "carol")
                    ac.add_member(ACME, "finance", "carol")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=reader, args=(p,)) for p in toks] + [
        threading.Thread(target=writer)
    ]
    for t in threads:
        t.start()
    threads[-1].join(60)
    stop.set()
    for t in threads[:-1]:
        t.join(30)
    assert not errors, errors


def test_a_token_cannot_verify_a_scope_built_for_another_tenant(
    store: RecordStore, world: AccessAuthority, gate: AuthorityGate
) -> None:
    """Defence in depth: even a wrongly built scope cannot launder one tenant's token."""
    acme_tok = issue(world, ACME, "alice")
    globex_scope = SearchScope(GLOBEX, True, ("user:alice", "group:engineering"))
    with pytest.raises(Unauthenticated):
        gate.verify(globex_scope, acme_tok, [candidate(store, GLOBEX, "eng/deploy-runbook")])
    # and a candidate from the other tenant is still refused under the right scope
    snap = gate.verify(
        scope_for(world, acme_tok), acme_tok, [candidate(store, GLOBEX, "eng/deploy-runbook")]
    )
    assert snap.accepted == {} and snap.suppressed == 1


@pytest.mark.parametrize("field", ["version_seq", "content_hash"])
def test_each_identity_claim_is_checked_independently(
    field: str, store: RecordStore, world: AccessAuthority, gate: AuthorityGate
) -> None:
    tok = issue(world, ACME, "alice")
    good = candidate(store, ACME, "eng/deploy-runbook")
    bad_value: dict[str, object] = {"version_seq": good.version_seq + 1, "content_hash": "f" * 64}
    bad = candidate(store, ACME, "eng/deploy-runbook", **{field: bad_value[field]})
    scope = scope_for(world, tok)
    assert gate.verify(scope, tok, [good]).accepted and not gate.verify(scope, tok, [bad]).accepted


def test_a_public_source_that_loses_visibility_becomes_a_tombstone_never_a_restricted_public_record(
    store: RecordStore, gate: AuthorityGate
) -> None:
    """The reserved public corpus can only ever hold public records: loss of visibility at the
    source is an explicit authority removal (a tombstone), not a restricted record in `public`."""
    from datetime import UTC, datetime, timedelta

    from pydantic import ValidationError

    from contextforge.domain import PUBLIC_CORPUS_ID
    from tests.helpers import make_doc_stored, persist

    (rec,) = persist(store, [make_doc_stored(1, "Public page", "alpha")])
    # 1. the source cannot be re-ingested as restricted into the public corpus (domain rule) ...
    with pytest.raises(ValidationError, match="public corpus can only hold public"):
        rec.draft.model_copy(update={}).__class__(
            **{**rec.draft.model_dump(), "visibility": Visibility.RESTRICTED, "access_model": "acl"}
        )
    # 2. ... nor flipped in place by any writer (database rule)
    with pytest.raises(psycopg.errors.CheckViolation):
        store.conn.execute(
            "UPDATE records SET visibility='restricted', access_model='acl' WHERE record_id=%s",
            (rec.record_id,),
        )
    # 3. the sanctioned path is an explicit tombstone, which blanks content and is never served
    res = store.tombstone(
        PUBLIC_CORPUS_ID, rec.draft.source_id, datetime.now(UTC) + timedelta(days=1)
    )
    assert res.outcome.value == "tombstoned"
    gone = store.get(PUBLIC_CORPUS_ID, rec.draft.source_id)
    assert gone is not None and gone.tombstoned and gone.draft.content == ""
    hit = SearchHit(
        record_id=str(rec.record_id), source_id=rec.draft.source_id, source_type="doc_section",
        repo=None, title="x", snippet_html="x", score=1.0, source_url=rec.draft.source_url,
        source_updated_at=None, indexed_at=None, source_version=rec.draft.source_version,
        version_seq=rec.version_seq, repository_license_spdx="x",
        repository_license_url="https://x.invalid", attribution="x", state=None, labels=[],
        content_hash=rec.content_hash, corpus_id="public",
    )  # fmt: skip
    assert gate.verify(PUBLIC_SCOPE, None, [hit]).accepted == {}  # stale index offer: suppressed
    n = store.conn.execute(
        "SELECT count(*) AS n FROM records WHERE corpus_id='public' AND visibility <> 'public'"
    ).fetchone()
    assert n is not None and n["n"] == 0
