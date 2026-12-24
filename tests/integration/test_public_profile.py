"""The public documentation-only profile, physically, against REAL PostgreSQL and OpenSearch.

A disposable database ``cfptest_public`` is created on the dedicated test PostgreSQL service and
dropped afterwards; indices are the usual disposable ``cf-test-*`` ones. Nothing touches the
development database or index.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from opensearchpy import OpenSearch
from pydantic import SecretStr

from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.db.migrate import migrate_up
from contextforge.db.store import RecordStore, connect
from contextforge.domain import RecordDraft, SourceType, Visibility
from contextforge.profile import (
    BuildRefused,
    ProfileViolation,
    apply_lockdown,
    build_public_from,
    verify_public_authority,
    verify_public_index,
)
from contextforge.retrieval.service import EmbedderProvider
from contextforge.search.opensearch_backend import OpenSearchBackend
from tests.fakes import FixtureEmbedder
from tests.helpers import make_doc_stored
from tests.integration.rig import Rig

ALLOWED = "gitdocs:fastapi/fastapi"


def doc(n: int, *, key: str = ALLOWED, **over: Any) -> RecordDraft:
    d = make_doc_stored(
        n,
        f"Page {n}",
        f"synthetic public documentation text {n}",
        parent=f"p{n}.md",
        repo="fastapi/fastapi",  # an ALLOWLISTED source: pinned commit, licence and rights agree
    ).draft
    return d.model_copy(update={"source_key": key, **over})


@pytest.fixture
def public_dsn(pg_dsn: str) -> Iterator[str]:
    info = psycopg.conninfo.conninfo_to_dict(pg_dsn)
    admin = psycopg.conninfo.make_conninfo(pg_dsn, dbname="postgres")
    target = psycopg.conninfo.make_conninfo(pg_dsn, dbname="cfptest_public")
    assert info["dbname"].endswith("_test")  # never touch anything else
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS cfptest_public WITH (FORCE)")
        c.execute("CREATE DATABASE cfptest_public")
    with connect(target) as conn:
        migrate_up(conn)
    try:
        yield target
    finally:
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute("DROP DATABASE IF EXISTS cfptest_public WITH (FORCE)")


@pytest.fixture
def locked(public_dsn: str):  # type: ignore[no-untyped-def]
    with connect(public_dsn) as conn:
        apply_lockdown(conn)
        yield conn


# ---------------------------------------------------------------- authority: constraints and verification
def test_an_unlocked_database_is_not_a_public_profile(store: RecordStore) -> None:
    assert verify_public_authority(store.conn) == ["no_profile_lock"]


def test_a_locked_empty_database_is_compliant_and_the_lock_is_idempotent(locked: Any) -> None:
    assert verify_public_authority(locked) == []
    apply_lockdown(locked)
    assert verify_public_authority(locked) == []


def test_the_database_refuses_every_kind_of_non_documentation_write(locked: Any) -> None:
    s = RecordStore(locked)
    bad = psycopg.errors.CheckViolation
    ok = doc(1)
    assert s.apply(ok).outcome.value == "inserted"
    issue = RecordDraft(
        source_id="github_issue:fastapi/fastapi#1",
        source_key="github:fastapi/fastapi",
        source_type=SourceType.GITHUB_ISSUE,
        source_url="https://github.com/fastapi/fastapi/issues/1",
        title="t",
        content="c",
        source_updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        source_version="v",
        repository_license_spdx="MIT",
        repository_license_url="https://x.invalid",
        attribution="a",
    )
    with pytest.raises(bad):
        s.apply(issue)
    with pytest.raises(bad):  # a documentation record from a source that is not allowlisted
        s.apply(doc(2, key="gitdocs:someone/else"))
    sandbox = ok.model_copy(
        update={
            "source_id": "sandbox_doc:x/y",
            "source_type": SourceType.SANDBOX_DOC,
            "corpus_id": "acme-eng",
            "visibility": Visibility.TENANT,
            "access_model": "tenant",
            "source_url": "https://sandbox.contextforge.invalid/x",
        }
    )
    with pytest.raises(Exception):  # noqa: B017 - domain validator or DB CHECK: either way refused
        s.apply(sandbox)
    for sql in (
        "INSERT INTO tenants (tenant_id, display_name) VALUES ('t1', 'x')",
        "INSERT INTO principals (tenant_id, principal_id, display_name) VALUES ('t1','p','x')",
        "INSERT INTO access_audit (actor, action) VALUES ('a', 'b')",
    ):
        with pytest.raises(Exception):  # noqa: B017 - trigger (or FK) refuses
            locked.execute(sql)
    n = locked.execute("SELECT count(*) AS n FROM records").fetchone()
    assert n is not None and n["n"] == 1 and verify_public_authority(locked) == []


def test_verification_detects_contents_even_when_a_constraint_is_bypassed(locked: Any) -> None:
    s = RecordStore(locked)
    s.apply(doc(1))
    locked.execute("ALTER TABLE records DROP CONSTRAINT records_public_profile_only")
    s.apply(doc(2, key="gitdocs:someone/else"))  # allowed by the (now missing) constraint
    locked.execute(
        "UPDATE records SET extra = extra - 'rights_status' WHERE source_id LIKE '%p1.md%'"
    )
    problems = set(verify_public_authority(locked))
    assert {"source_not_allowlisted", "rights_not_reviewed", "constraint_missing"} <= problems


def test_lockdown_never_adopts_a_database_that_already_holds_tenancy_rows(public_dsn: str) -> None:
    with connect(public_dsn) as conn:
        conn.execute("INSERT INTO tenants (tenant_id, display_name) VALUES ('acme-eng', 'x')")
        with pytest.raises(ProfileViolation):
            apply_lockdown(conn)
        assert verify_public_authority(conn) == ["no_profile_lock"]


# ---------------------------------------------------------------- the copy from a dev-like database
def seed_source(store: RecordStore) -> None:
    for n in (1, 2, 3):
        store.apply(doc(n))
    store.apply(doc(4, key="gitdocs:someone/else"))  # an unlisted source in the "dev" data
    store.apply(
        RecordDraft(
            source_id="github_issue:fastapi/fastapi#9",
            source_key="github:fastapi/fastapi",
            source_type=SourceType.GITHUB_ISSUE,
            source_url="https://github.com/fastapi/fastapi/issues/9",
            title="ISSUE-BODY-MARKER",
            content="ISSUE-BODY-MARKER",
            source_updated_at=datetime(2026, 1, 1, tzinfo=UTC),
            source_version="v",
            repository_license_spdx="MIT",
            repository_license_url="https://x.invalid",
            attribution="a",
        )
    )
    store.save_sync_state(
        "public",
        ALLOWED,
        SourceType.DOC_SECTION,
        status="ok",
        checkpoint={"commit": "abc"},
        run={"n": 3},
        error=None,
        success=True,
    )
    store.save_sync_state(
        "public",
        "github:fastapi/fastapi",
        SourceType.GITHUB_ISSUE,
        status="ok",
        checkpoint={"since": "x"},
        run={},
        error=None,
        success=True,
    )


def test_build_copies_only_eligible_documentation_with_identical_identity(
    store: RecordStore, pg_dsn: str, locked: Any
) -> None:
    seed_source(store)
    summary = build_public_from(pg_dsn, locked)
    assert (
        summary["source_records"] == 3
        and summary["applied"] == {"inserted": 3}
        and summary["problems"] == []
    )
    mine = {r.draft.source_id: r for r in RecordStore(locked).page_records(None, 100)}
    theirs = {r.draft.source_id: r for r in store.page_records(None, 100)}
    assert len(mine) == 3
    for sid, r in mine.items():  # identity preserved exactly
        assert (
            r.record_id,
            r.content_hash,
            r.version_seq,
            r.draft.source_version,
            r.draft.source_url,
        ) == (
            theirs[sid].record_id,
            theirs[sid].content_hash,
            theirs[sid].version_seq,
            theirs[sid].draft.source_version,
            theirs[sid].draft.source_url,
        )
    blob = repr(locked.execute("SELECT * FROM records").fetchall()) + repr(
        locked.execute("SELECT * FROM sync_state").fetchall()
    )
    assert (
        "ISSUE-BODY-MARKER" not in blob
        and "someone/else" not in blob
        and "github:fastapi" not in blob
    )
    states = {r["source_key"] for r in locked.execute("SELECT source_key FROM sync_state")}
    assert states == {ALLOWED}
    assert build_public_from(pg_dsn, locked)["applied"] == {"duplicate": 3}  # idempotent


def test_build_refuses_unlocked_targets_and_renumbered_sources(
    store: RecordStore, pg_dsn: str, public_dsn: str, locked: Any
) -> None:
    store.apply(doc(1))
    newer = doc(
        1,
        source_version="v2",
        source_updated_at=datetime(2026, 6, 1, tzinfo=UTC),
        content="changed",
    )
    store.apply(newer)  # version_seq 2: copying it would change the frozen identity
    with pytest.raises(BuildRefused):
        build_public_from(pg_dsn, locked)
    assert build_public_from(pg_dsn, locked, allow_renumber=True)["applied"] == {"inserted": 1}
    with (
        connect(psycopg.conninfo.make_conninfo(pg_dsn, dbname="postgres")) as other,
        pytest.raises(BuildRefused),
    ):
        build_public_from(pg_dsn, other)  # a database with no lock is refused


# ---------------------------------------------------------------- serving index: physical checks
def test_the_serving_index_must_contain_only_eligible_documentation(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    from tests.helpers import make_stored

    assert verify_public_index(os_client, os_backend.alias) == []
    pub = make_doc_stored(1, "Public", "documentation text", repo="fastapi/fastapi")
    os_backend.index_records([pub])
    os_backend.refresh()
    assert verify_public_index(os_client, os_backend.alias) == []
    sandbox = make_doc_stored(
        2, "Sandbox", "synthetic", corpus_id="acme-eng", visibility="tenant", repo="fastapi/fastapi"
    )
    issue = make_stored(7, "an issue", "issue text")
    os_backend.index_records([sandbox, issue])
    os_backend.refresh()
    assert verify_public_index(os_client, os_backend.alias) == ["ineligible_documents_in_index"]


def test_an_alias_over_two_indices_is_not_a_single_physical_index(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    extra = f"{os_backend.alias}-extra"
    os_client.indices.create(index=extra)
    try:
        os_client.indices.put_alias(index=extra, name=os_backend.alias)
        assert verify_public_index(os_client, os_backend.alias) == ["alias_not_single_index"]
    finally:
        os_client.indices.delete(index=extra, params={"ignore_unavailable": "true"})


# ---------------------------------------------------------------- the API on the public profile, end to end
def test_public_api_serves_docs_fails_closed_and_reports_violations_generically(
    public_dsn: str, locked: Any, fx_backend: OpenSearchBackend, os_client: OpenSearch, os_url: str
) -> None:
    store = RecordStore(locked)
    for n in (1, 2, 3):
        store.apply(doc(n))
    rig = Rig(store, fx_backend, public_dsn, os_client)
    rig.worker(batch=20).drain()
    fx_backend.refresh()
    cfg = (
        Settings.model_construct(  # bypass only the dev-port rule: the test services use dev ports
            **{
                **Settings(_env_file=None).model_dump(),
                "profile": "public",
                "database_url": SecretStr(public_dsn),
                "opensearch_url": os_url,
                "opensearch_alias": fx_backend.alias,
            }  # type: ignore[call-arg]
        )
    )
    app = create_app(
        cfg, backend=fx_backend, embedders=EmbedderProvider(lambda: FixtureEmbedder())
    )  # real profile check
    client = TestClient(app, raise_server_exceptions=False)
    r = client.get(
        "/v1/public/search",
        params={"q": "synthetic public documentation", "mode": "bm25", "limit": 10},
    )
    assert r.status_code == 200 and r.json()["count"] == 3 and r.json()["scope"] == "public"
    ctx = client.post(
        "/v1/public/context",
        json={"query": "synthetic public documentation", "mode": "bm25", "token_budget": 2000},
    )
    assert ctx.status_code == 200 and ctx.json()["scope"] == "public"
    assert client.get("/readyz").json()["checks"]["profile"]["ok"] is True
    paths = set(client.get("/openapi.json").json()["paths"])
    assert not any("sandbox" in p for p in paths)
    # a tombstone in the authority is enforced before projection, and still after
    store.tombstone("public", doc(1).source_id, datetime(2026, 12, 1, tzinfo=UTC))
    assert (
        client.get(
            "/v1/public/search", params={"q": "synthetic public documentation", "mode": "bm25"}
        ).json()["count"]
        == 2
    )
    rig.worker(batch=20).drain()
    fx_backend.refresh()
    assert (
        client.get(
            "/v1/public/search", params={"q": "synthetic public documentation", "mode": "bm25"}
        ).json()["count"]
        == 2
    )
    # a foreign document appears in the serving index: readiness fails generically, new starts refuse
    fx_backend.index_records(
        [make_doc_stored(9, "Sandbox", "synthetic", corpus_id="acme-eng", visibility="tenant")]
    )
    fx_backend.refresh()
    bad = client.get("/readyz")
    assert (
        bad.status_code == 503
        and bad.json()["checks"]["profile"]["detail"] == "public profile check failing"
    )
    for leak in ("acme", "sandbox", "ineligible", "tenant"):
        assert leak not in bad.text.lower()
    with pytest.raises(ProfileViolation):
        create_app(cfg, backend=fx_backend, embedders=EmbedderProvider(lambda: FixtureEmbedder()))
    # authority unavailable: fail closed (the verifier's own database is gone)
    dead = Settings.model_construct(
        **{
            **cfg.model_dump(),
            "database_url": SecretStr("postgresql://cfx:pw-x@127.0.0.1:1/cf_public"),
        }
    )
    app2 = create_app(
        dead,
        backend=fx_backend,
        embedders=EmbedderProvider(lambda: FixtureEmbedder()),
        profile_check=lambda: [],
    )
    r2 = TestClient(app2, raise_server_exceptions=False).get(
        "/v1/public/search", params={"q": "synthetic"}
    )
    assert r2.status_code == 503 and "results" not in r2.text
    assert uuid is not None
