"""Phase 6 closure corrections (B1-B3) against REAL PostgreSQL and OpenSearch, disposable data only.

Databases are the disposable ``cfptest_public`` (see test_public_profile.py); indices are the usual
``cf-test-*`` ones. All documents are SYNTHETIC. Nothing touches the development database/index.
"""

from __future__ import annotations

import argparse
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from opensearchpy import OpenSearch
from pydantic import SecretStr

from contextforge import cli
from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.db.store import RecordStore
from contextforge.profile import (
    POLICY_DIGEST,
    BuildRefused,
    ProfileViolation,
    _guard_digest,
    _guard_state,
    apply_lockdown,
    build_public_from,
    verify_endpoints,
    verify_public_authority,
    verify_public_guard,
    verify_public_index,
)
from contextforge.retrieval.service import EmbedderProvider
from contextforge.retrieval.verify import AuthorityGate, AuthorityUnavailable
from contextforge.search.opensearch_backend import OpenSearchBackend, endpoint_clients
from contextforge.sources import RIGHTS_LOCAL_ONLY
from tests.fakes import FixtureEmbedder
from tests.helpers import make_doc_stored
from tests.integration.rig import Rig
from tests.integration.test_public_profile import doc, locked, public_dsn, seed_source

__all__ = ["locked", "public_dsn"]


def approved(n: int = 1, **kw: Any) -> Any:
    return make_doc_stored(
        n, f"Approved {n}", "approved documentation", repo="fastapi/fastapi", **kw
    )


# ---------------------------------------------------------------- B3: the lock's own integrity
def test_a_fresh_lock_is_compliant_and_records_the_policy_and_guard_digests(locked: Any) -> None:
    row = locked.execute("SELECT * FROM profile_lock").fetchone()
    assert row["policy_digest"] == POLICY_DIGEST
    assert row["guard_digest"] == _guard_digest(_guard_state(locked))
    assert verify_public_guard(locked) == [] and verify_public_authority(locked) == []


@pytest.mark.parametrize(
    ("sabotage", "expected"),
    [
        ("ALTER TABLE records DROP CONSTRAINT records_public_profile_only", "constraint_missing"),
        (
            "ALTER TABLE sync_state DROP CONSTRAINT sync_state_public_profile_only",
            "constraint_missing",
        ),
        (
            "ALTER TABLE principals DISABLE TRIGGER cf_public_forbid_principals",
            "trigger_missing_or_disabled",
        ),
        ("DROP TRIGGER cf_public_forbid_sessions ON sessions", "trigger_missing_or_disabled"),
        ("DELETE FROM profile_lock", "profile_lock_invalid"),
        ("UPDATE profile_lock SET policy_digest = NULL", "policy_outdated"),
        ("UPDATE profile_lock SET guard_digest = 'x'", "guard_changed"),
    ],
)
def test_verification_detects_a_missing_disabled_or_altered_guard(
    locked: Any, sabotage: str, expected: str
) -> None:
    locked.execute(sabotage)
    assert expected in verify_public_guard(locked)
    assert expected in verify_public_authority(locked)


def test_a_constraint_replaced_by_a_weaker_one_of_the_same_name_is_detected(locked: Any) -> None:
    locked.execute("ALTER TABLE records DROP CONSTRAINT records_public_profile_only")
    locked.execute("ALTER TABLE records ADD CONSTRAINT records_public_profile_only CHECK (true)")
    assert "guard_changed" in verify_public_guard(locked)
    apply_lockdown(locked)  # re-running init restores the real guard (idempotent repair)
    assert verify_public_authority(locked) == []


def test_a_not_validated_constraint_is_not_trusted(locked: Any) -> None:
    locked.execute("ALTER TABLE records DROP CONSTRAINT records_public_profile_only")
    locked.execute(
        "ALTER TABLE records ADD CONSTRAINT records_public_profile_only CHECK (true) NOT VALID"
    )
    assert {"constraint_missing", "guard_changed"} & set(verify_public_guard(locked))


def test_a_database_whose_name_is_not_a_public_one_cannot_be_locked(pg_dsn: str) -> None:
    from contextforge.db.store import connect

    with connect(pg_dsn) as conn, pytest.raises(ProfileViolation):
        apply_lockdown(conn)  # contextforge_test: not *_public
    with connect(pg_dsn) as conn:
        assert verify_public_guard(conn) == ["no_profile_lock"]


def test_the_lock_refuses_to_adopt_a_database_holding_non_eligible_records(public_dsn: str) -> None:
    from contextforge.db.store import connect

    with connect(public_dsn) as conn:
        RecordStore(conn).apply(doc(1, key="gitdocs:someone/else"))
        with pytest.raises(ProfileViolation):
            apply_lockdown(conn)
        assert verify_public_guard(conn) == ["no_profile_lock"]  # rolled back whole: no half lock


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: {"extra": {**d.extra, "rights_status": RIGHTS_LOCAL_ONLY}},
        lambda d: {"extra": {k: v for k, v in d.extra.items() if k != "rights_status"}},
        lambda d: {"extra": {**d.extra, "commit": "b" * 40}},
        lambda d: {"extra": {**d.extra, "repo": "opensearch-project/documentation-website"}},
        lambda d: {"source_url": d.source_url.replace("fastapi/fastapi", "someone/else")},
        lambda d: {"source_url": d.source_url.replace("blob/", "blob/0")},
        lambda d: {"source_id": d.source_id.replace("fastapi/fastapi", "someone/else")},
        lambda d: {"repository_license_spdx": "GPL-3.0"},
        lambda d: {"repository_license_url": "https://example.com/LICENSE"},
        lambda d: {"extra": {**d.extra, "content_license_spdx": "GPL-3.0"}},
        lambda d: {"source_key": "gitdocs:opensearch-project/documentation-website"},
    ],
)
def test_the_locked_authority_rejects_every_inconsistent_or_unreviewed_record(
    locked: Any, mutate: Any
) -> None:
    good = approved().draft
    RecordStore(locked).apply(good)  # control: the consistent record IS accepted
    bad = approved(2).draft
    bad = bad.model_copy(update=mutate(bad))
    with pytest.raises(psycopg.errors.CheckViolation):
        RecordStore(locked).apply(bad)
    assert locked.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 1


def test_the_sync_state_check_admits_only_allowlisted_sources(locked: Any) -> None:
    from datetime import UTC, datetime

    from contextforge.domain import SourceType

    s = RecordStore(locked)
    ok = dict(status="ok", checkpoint={}, run={}, error=None, success=True)
    s.save_sync_state("public", "gitdocs:fastapi/fastapi", SourceType.DOC_SECTION, **ok)
    with pytest.raises(psycopg.errors.CheckViolation):
        s.save_sync_state("public", "gitdocs:someone/else", SourceType.DOC_SECTION, **ok)
    with pytest.raises(psycopg.errors.CheckViolation):
        s.save_sync_state("public", "github:fastapi/fastapi", SourceType.DOC_SECTION, **ok)
    assert datetime.now(UTC)


# ---------------------------------------------------------------- B3: build is prevalidated and atomic
def _rows(conn: Any) -> int:
    return int(conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"])


@pytest.mark.parametrize(
    "sabotage",
    [
        "ALTER TABLE records DROP CONSTRAINT records_public_profile_only",
        "ALTER TABLE principals DISABLE TRIGGER cf_public_forbid_principals",
        "UPDATE profile_lock SET policy_digest = NULL",
        "UPDATE profile_lock SET guard_digest = 'x'",
        "DELETE FROM profile_lock",
    ],
)
def test_build_refuses_any_noncompliant_target_before_writing_anything(
    store: RecordStore,
    pg_dsn: str,
    locked: Any,
    sabotage: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_source(store)
    locked.execute(sabotage)
    attempts: list[int] = []
    real = RecordStore.apply

    def counting(self: RecordStore, draft: Any) -> Any:
        attempts.append(1)
        return real(self, draft)

    monkeypatch.setattr(RecordStore, "apply", counting)
    with pytest.raises(BuildRefused):
        build_public_from(pg_dsn, locked)
    assert attempts == []  # refused BEFORE a single write was even attempted (not rolled back)
    assert _rows(locked) == 0
    assert locked.execute("SELECT count(*) AS n FROM sync_state").fetchone()["n"] == 0


def test_build_refuses_a_target_that_already_holds_a_violation(
    store: RecordStore, pg_dsn: str, locked: Any
) -> None:
    seed_source(store)
    locked.execute("ALTER TABLE records DROP CONSTRAINT records_public_profile_only")
    RecordStore(locked).apply(doc(9, key="gitdocs:someone/else"))
    n = _rows(locked)
    with pytest.raises(BuildRefused):
        build_public_from(pg_dsn, locked)
    assert _rows(locked) == n


def test_build_refuses_a_source_with_a_noncompliant_allowlisted_record_and_writes_nothing(
    store: RecordStore, pg_dsn: str, locked: Any
) -> None:
    seed_source(store)
    bad = doc(5).model_copy(update={"extra": {**doc(5).extra, "rights_status": RIGHTS_LOCAL_ONLY}})
    store.apply(bad)  # an allowlisted source key whose record is unreviewed
    with pytest.raises(BuildRefused):
        build_public_from(pg_dsn, locked)
    assert _rows(locked) == 0


def test_build_refuses_a_source_record_with_inconsistent_provenance(
    store: RecordStore, pg_dsn: str, locked: Any
) -> None:
    seed_source(store)
    d = doc(6)
    store.apply(d.model_copy(update={"extra": {**d.extra, "commit": "c" * 40}}))
    with pytest.raises(BuildRefused):
        build_public_from(pg_dsn, locked)
    assert _rows(locked) == 0


def test_build_refuses_when_source_and_target_are_the_same_database(
    store: RecordStore, locked: Any, public_dsn: str
) -> None:
    RecordStore(locked).apply(doc(1))
    before = _rows(locked)
    with pytest.raises(BuildRefused):
        build_public_from(public_dsn, locked)  # the target as its own source
    assert _rows(locked) == before


def test_a_failure_in_the_middle_of_a_copy_leaves_no_partial_target(
    store: RecordStore, pg_dsn: str, locked: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_source(store)
    real = RecordStore.apply
    calls = {"n": 0}

    def flaky(self: RecordStore, draft: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("synthetic failure after two writes")
        return real(self, draft)

    monkeypatch.setattr(RecordStore, "apply", flaky)
    with pytest.raises(RuntimeError):
        build_public_from(pg_dsn, locked)
    monkeypatch.undo()
    assert _rows(locked) == 0  # the two writes that succeeded were rolled back with the rest
    assert locked.execute("SELECT count(*) AS n FROM index_outbox").fetchone()["n"] == 0
    assert build_public_from(pg_dsn, locked)["applied"] == {"inserted": 3}  # and a retry is clean


def test_a_failed_post_copy_verification_discards_the_whole_copy(
    store: RecordStore, pg_dsn: str, locked: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_source(store)
    import contextforge.profile as profile

    real = profile.verify_public_authority
    calls = {"n": 0}

    def later_fails(conn: Any) -> list[str]:
        calls["n"] += 1
        return real(conn) if calls["n"] == 1 else ["ineligible_records"]

    monkeypatch.setattr(profile, "verify_public_authority", later_fails)
    with pytest.raises(BuildRefused):
        build_public_from(pg_dsn, locked)
    monkeypatch.undo()
    assert _rows(locked) == 0


def test_the_source_snapshot_is_read_only(store: RecordStore, pg_dsn: str, locked: Any) -> None:
    seed_source(store)
    before = _rows(store.conn)
    build_public_from(pg_dsn, locked)
    assert _rows(store.conn) == before  # the source is never written


# ---------------------------------------------------------------- B1: the physical index
def _put_alias(os_client: OpenSearch, backend: OpenSearchBackend, body: dict[str, Any]) -> None:
    os_client.indices.put_alias(index=backend.index_name, name=backend.alias, body=body)


def test_alias_routing_is_rejected(os_backend: OpenSearchBackend, os_client: OpenSearch) -> None:
    os_backend.index_records([approved()])
    os_backend.refresh()
    assert (
        verify_public_index(os_client, os_backend.alias, expected_index=os_backend.index_name) == []
    )
    _put_alias(os_client, os_backend, {"routing": "1"})
    assert "alias_filter_or_routing" in verify_public_index(os_client, os_backend.alias)


def test_a_filter_that_hides_an_ineligible_document_is_rejected_and_the_count_is_physical(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    from tests.helpers import make_stored

    os_backend.index_records([approved(), make_stored(7, "Synthetic issue", "ISSUE-CANARY")])
    os_backend.refresh()
    _put_alias(os_client, os_backend, {"filter": {"term": {"source_type": "doc_section"}}})
    problems = verify_public_index(os_client, os_backend.alias)
    assert {"alias_filter_or_routing", "ineligible_documents_in_index"} <= set(problems)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: {"extra": {**d.extra, "rights_status": RIGHTS_LOCAL_ONLY}},
        lambda d: {"extra": {k: v for k, v in d.extra.items() if k != "rights_status"}},  # missing
        lambda d: {"extra": {**d.extra, "commit": "b" * 40}},
        lambda d: {"extra": {k: v for k, v in d.extra.items() if k != "commit"}},
        lambda d: {"repository_license_spdx": "GPL-3.0"},
        lambda d: {"extra": {**d.extra, "content_license_spdx": "GPL-3.0"}},
        lambda d: {"source_key": "gitdocs:someone/else"},
        lambda d: {"visibility": "tenant", "access_model": "tenant"},
        lambda d: {"acl_principals": ("user:alice",)},
    ],
)
def test_the_index_verifier_validates_every_required_field_including_missing_ones(
    os_backend: OpenSearchBackend, os_client: OpenSearch, mutate: Any
) -> None:
    from contextforge.domain import AccessModel, Visibility

    rec = approved()
    upd = mutate(rec.draft)
    if "visibility" in upd:
        upd = {
            "visibility": Visibility.TENANT,
            "access_model": AccessModel.TENANT,
            "corpus_id": "public",
        }
        upd["source_url"] = rec.draft.source_url
    try:
        draft = rec.draft.model_copy(update=upd)
    except Exception:
        pytest.skip("the domain model itself refuses this combination")
    bad = rec.model_copy(update={"draft": draft})
    os_backend.index_records([approved(3), bad])
    os_backend.refresh()
    assert "ineligible_documents_in_index" in verify_public_index(os_client, os_backend.alias)


def test_an_alias_that_points_at_a_different_index_than_expected_is_rejected(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    assert "unexpected_index" in verify_public_index(
        os_client, os_backend.alias, expected_index=os_backend.index_name + "-other"
    )


def test_endpoint_clients_of_one_real_cluster_agree_and_a_dead_endpoint_is_tolerated(
    os_url: str,
) -> None:
    s = Settings.model_construct(
        **{
            **Settings(_env_file=None).model_dump(),
            "opensearch_url": os_url,
            "opensearch_urls": [os_url, "http://127.0.0.1:1"],  # the second endpoint is dead
        }
    )
    clients = endpoint_clients(s)
    assert len(clients) == 2
    assert verify_endpoints(clients) == []  # same cluster; the dead one is skipped
    assert verify_endpoints(clients[1:]) == ["no_reachable_endpoint"]


# ---------------------------------------------------------------- B2: serving stays closed after startup
def _public_app(
    public_dsn: str, fx_backend: OpenSearchBackend, os_url: str, **extra: Any
) -> TestClient:
    cfg = Settings.model_construct(
        **{
            **Settings(_env_file=None).model_dump(),
            "profile": "public",
            "database_url": SecretStr(public_dsn),
            "opensearch_url": os_url,
            "opensearch_urls": [],
            "opensearch_alias": fx_backend.alias,
            **extra,
        }
    )
    app = create_app(cfg, backend=fx_backend, embedders=EmbedderProvider(lambda: FixtureEmbedder()))
    return TestClient(app, raise_server_exceptions=False)


def _project(
    locked: Any, public_dsn: str, fx_backend: OpenSearchBackend, os_client: OpenSearch
) -> Rig:
    rig = Rig(RecordStore(locked), fx_backend, public_dsn, os_client)
    rig.worker(batch=20).drain()
    fx_backend.refresh()
    return rig


def _weaken_and_resign(conn: Any) -> None:
    """Simulate a database superuser who replaces the guard with a weaker one of the same name AND
    rewrites the recorded digest: the structural guard then passes, so only the per-record
    eligibility predicate stands between an ineligible row and a response."""
    conn.execute("ALTER TABLE records DROP CONSTRAINT records_public_profile_only")
    conn.execute("ALTER TABLE records ADD CONSTRAINT records_public_profile_only CHECK (true)")
    conn.execute("UPDATE profile_lock SET guard_digest = %s", (_guard_digest(_guard_state(conn)),))


@pytest.mark.parametrize("endpoint", ["search", "context"])
@pytest.mark.parametrize("mode", ["bm25", "vector", "hybrid"])
def test_even_with_a_forged_structural_guard_an_ineligible_record_is_never_served(
    public_dsn: str, locked: Any, fx_backend: OpenSearchBackend, os_client: OpenSearch,
    os_url: str, mode: str, endpoint: str,
) -> None:  # fmt: skip
    store = RecordStore(locked)
    store.apply(approved().draft)
    _weaken_and_resign(locked)
    bad = make_doc_stored(2, "REVIEW-CANARY", "uniquerightscanary", repo="fastapi/fastapi").draft
    store.apply(bad.model_copy(update={"extra": {**bad.extra, "rights_status": RIGHTS_LOCAL_ONLY}}))
    _project(locked, public_dsn, fx_backend, os_client)
    assert verify_public_guard(locked) == []  # the structure looks fine; the DATA is not
    client = _public_app_no_startup_check(public_dsn, fx_backend, os_url)
    if endpoint == "search":
        res = client.get("/v1/public/search", params={"q": "uniquerightscanary", "mode": mode})
        approved_hit = client.get(
            "/v1/public/search", params={"q": "approved documentation", "mode": mode}
        )
    else:
        body = {"query": "uniquerightscanary", "mode": mode, "token_budget": 2000}
        res = client.post("/v1/public/context", json=body)
        approved_hit = client.post(
            "/v1/public/context", json={**body, "query": "approved documentation"}
        )
    assert res.status_code in (200, 503) and "REVIEW-CANARY" not in res.text
    assert "uniquerightscanary" not in res.text
    assert approved_hit.status_code == 200 and "Approved" in approved_hit.text  # no collateral loss


def _public_app_no_startup_check(
    public_dsn: str, fx_backend: OpenSearchBackend, os_url: str
) -> TestClient:
    cfg = Settings.model_construct(
        **{
            **Settings(_env_file=None).model_dump(),
            "profile": "public",
            "database_url": SecretStr(public_dsn),
            "opensearch_url": os_url,
            "opensearch_urls": [],
            "opensearch_alias": fx_backend.alias,
        }
    )
    app = create_app(
        cfg,
        backend=fx_backend,
        embedders=EmbedderProvider(lambda: FixtureEmbedder()),
        profile_check=lambda: [],  # the startup probe is deliberately blind: only per-request counts
    )
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("endpoint", ["search", "context", "sources"])
def test_a_failed_guard_fails_the_whole_public_surface_closed_without_an_oracle(
    public_dsn: str, locked: Any, fx_backend: OpenSearchBackend, os_client: OpenSearch,
    os_url: str, endpoint: str,
) -> None:  # fmt: skip
    RecordStore(locked).apply(approved().draft)
    _project(locked, public_dsn, fx_backend, os_client)
    client = _public_app(public_dsn, fx_backend, os_url)
    ok = client.get("/v1/public/search", params={"q": "approved documentation", "mode": "bm25"})
    assert ok.status_code == 200 and ok.json()["count"] == 1
    locked.execute("ALTER TABLE principals DISABLE TRIGGER cf_public_forbid_principals")
    if endpoint == "search":
        r = client.get("/v1/public/search", params={"q": "approved documentation", "mode": "bm25"})
    elif endpoint == "context":
        r = client.post(
            "/v1/public/context", json={"query": "approved documentation", "mode": "bm25"}
        )
    else:
        r = client.get("/v1/public/sources")
    assert r.status_code == 503 and "Approved" not in r.text and "results" not in r.text
    assert client.get("/readyz").status_code == 503  # and it is never represented as healthy


def test_the_public_gate_fails_closed_directly_when_the_lock_is_gone(
    public_dsn: str, locked: Any
) -> None:
    from contextforge.access.scope import SearchScope

    gate = AuthorityGate(public_dsn, 2000, profile="public")
    gate.verify(SearchScope.public(), None, [])  # healthy: an empty batch verifies
    locked.execute("DELETE FROM profile_lock")
    with pytest.raises(AuthorityUnavailable):
        gate.verify(SearchScope.public(), None, [])
    with pytest.raises(ValueError):
        AuthorityGate(public_dsn, 2000, profile="staging")


def test_the_dev_gate_is_unchanged_and_serves_unlocked_data(
    store: RecordStore, pg_dsn: str
) -> None:
    from contextforge.access.scope import SearchScope

    gate = AuthorityGate(pg_dsn, 2000)  # default profile: dev
    gate.verify(SearchScope.public(), None, [])  # no profile_lock required, nothing refused


# ---------------------------------------------------------------- B3: CLI against real services
def _public_settings(public_dsn: str, os_url: str, alias: str, **extra: Any) -> Settings:
    return Settings.model_construct(
        **{
            **Settings(_env_file=None).model_dump(),
            "profile": "public",
            "database_url": SecretStr(public_dsn),
            "opensearch_url": os_url,
            "opensearch_urls": [],
            "opensearch_alias": alias,
            **extra,
        }
    )


def test_profile_init_exits_nonzero_for_a_database_that_cannot_be_locked(
    pg_dsn: str, os_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    s = _public_settings(pg_dsn, os_url, "cfpub-x")  # contextforge_test: not a *_public database
    args = argparse.Namespace(command="profile", sub="init")
    assert cli._profile_cmd(args, s) == 2
    assert "refused" in capsys.readouterr().err


def test_profile_init_locks_a_public_database_and_reports_it(
    public_dsn: str, os_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    s = _public_settings(public_dsn, os_url, "cfpub-x")
    assert cli._profile_cmd(argparse.Namespace(command="profile", sub="init"), s) == 0
    out = capsys.readouterr().out
    assert '"locked": true' in out and '"problems": []' in out


def test_the_cli_guard_blocks_a_poisoned_index_but_lets_index_create_bootstrap_a_missing_one(
    public_dsn: str, locked: Any, os_backend: OpenSearchBackend, os_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    s = _public_settings(public_dsn, os_url, os_backend.alias)
    search = argparse.Namespace(command="search")
    assert cli._public_guard(search, s) is None  # compliant authority + clean (empty) index
    os_backend.index_records(
        [make_doc_stored(5, "Foreign", "x", corpus_id="acme-eng", visibility="tenant")]
    )
    os_backend.refresh()
    for ns in (
        search,
        argparse.Namespace(command="index", sub="sync"),
        argparse.Namespace(command="reconcile"),
    ):
        assert cli._public_guard(ns, s) == 2
    err = capsys.readouterr().err
    assert "ineligible_documents_in_index" in err and "acme" not in err
    # bootstrap: ONLY a target that does not exist at all may be created ...
    absent = _public_settings(public_dsn, os_url, "cfpub-does-not-exist-yet")
    assert cli._public_guard(argparse.Namespace(command="index", sub="create"), absent) is None
    assert cli._public_guard(argparse.Namespace(command="search"), absent) == 2  # ... not read
    # ... and never over a half-present or poisoned target
    assert cli._public_guard(argparse.Namespace(command="index", sub="create"), s) == 2


def test_the_cli_guard_blocks_everything_when_the_authority_is_not_locked(
    store: RecordStore, pg_dsn: str, os_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    s = _public_settings(pg_dsn, os_url, "cfpub-x")
    for ns in (
        argparse.Namespace(command="worker", sub="run"),
        argparse.Namespace(command="status"),
        argparse.Namespace(command="ingest", sub="git-docs"),
    ):
        assert cli._public_guard(ns, s) == 2
    assert "no_profile_lock" in capsys.readouterr().err


def test_a_raw_document_missing_required_fields_is_ineligible(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    """Bypass the projection entirely: a document lacking each required field in turn."""
    from contextforge.search.mapping import to_document

    rec = approved()
    full = to_document(rec, version=3)
    for i, field in enumerate(
        ("rights_status", "commit", "repo", "source_key", "access_model", "content_license_spdx")
    ):
        os_client.index(
            index=os_backend.index_name,
            id=f"raw-missing-{i}",
            body={k: v for k, v in full.items() if k != field},
            params={"refresh": "true"},
        )
        assert "ineligible_documents_in_index" in verify_public_index(
            os_client, os_backend.alias
        ), field
        os_client.delete(
            index=os_backend.index_name, id=f"raw-missing-{i}", params={"refresh": "true"}
        )
    os_client.index(
        index=os_backend.index_name, id="raw-whole", body=full, params={"refresh": "true"}
    )
    assert (
        verify_public_index(os_client, os_backend.alias) == []
    )  # control: the complete one passes
