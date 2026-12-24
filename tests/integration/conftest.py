"""Integration fixtures: REAL PostgreSQL and REAL OpenSearch, no fakes.

Selected only with ``pytest -m integration -o addopts=''``. If a required service is not
configured or reachable the tests FAIL (they are never silently skipped), so a green run
means the services were actually exercised.

Safety: the database must be named ``*_test`` (its public schema is wiped) and every
OpenSearch index created here is named ``cf-test-*`` and deleted afterwards.
"""

from __future__ import annotations

import os
import secrets
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from opensearchpy import OpenSearch

from contextforge.config import Settings
from contextforge.db.migrate import migrate_up
from contextforge.db.store import RecordStore, connect
from contextforge.retrieval.runtime import MODEL_SPEC
from contextforge.search.opensearch_backend import OpenSearchBackend
from tests.fakes import FIXTURE_MODEL_KEY
from tests.integration.rig import Rig


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "integration" in str(item.path):
            item.add_marker(pytest.mark.integration)


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.fail(f"{name} must be set to run integration tests (see README)", pytrace=False)
    return value


@pytest.fixture(scope="session")
def pg_dsn() -> str:
    dsn = _require("CONTEXTFORGE_TEST_DATABASE_URL")
    dbname = psycopg.conninfo.conninfo_to_dict(dsn).get("dbname", "")
    if not str(dbname).endswith("_test"):
        pytest.fail("refusing to run: test database name must end with _test", pytrace=False)
    with connect(dsn) as conn:  # fails loudly if unreachable
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        migrate_up(conn)
    return dsn


@pytest.fixture
def store(pg_dsn: str) -> Iterator[RecordStore]:
    with connect(pg_dsn) as conn:
        conn.execute(
            "TRUNCATE records, record_versions, record_conflicts, sync_state "
            "RESTART IDENTITY CASCADE"
        )
        yield RecordStore(conn)


@pytest.fixture(scope="session")
def os_url() -> str:
    return _require("CONTEXTFORGE_TEST_OPENSEARCH_URL")


@pytest.fixture(scope="module")
def os_client(os_url: str) -> OpenSearch:
    client = OpenSearch(hosts=[os_url], timeout=10)
    deadline = time.time() + 60
    while True:
        try:
            client.cluster.health(params={"wait_for_status": "yellow", "request_timeout": 10})
            return client
        except Exception as exc:
            if time.time() > deadline:
                pytest.fail(f"OpenSearch not reachable at the test URL: {type(exc).__name__}")
            time.sleep(2)


@pytest.fixture
def os_backend(os_client: OpenSearch) -> Iterator[OpenSearchBackend]:
    """A disposable v3 index built for the REAL pinned model key (only the key; no weights)."""
    alias = f"cf-test-{secrets.token_hex(4)}"
    backend = OpenSearchBackend(os_client, alias, model_key=MODEL_SPEC.key)
    assert backend.alias.startswith("cf-test-")
    backend.ensure_index()
    try:
        yield backend
    finally:
        os_client.indices.delete(index=backend.index_name, params={"ignore_unavailable": "true"})


@pytest.fixture
def fx_backend(os_client: OpenSearch) -> Iterator[OpenSearchBackend]:
    """A disposable v3 index for the deterministic FIXTURE embedder (controlled vector tests)."""
    alias = f"cf-test-{secrets.token_hex(4)}"
    backend = OpenSearchBackend(os_client, alias, model_key=FIXTURE_MODEL_KEY)
    assert backend.alias.startswith("cf-test-")
    backend.ensure_index()
    try:
        yield backend
    finally:
        for name in (f"{alias}-v2", f"{alias}-v3"):
            os_client.indices.delete(index=name, params={"ignore_unavailable": "true"})


@pytest.fixture
def real_settings(pg_dsn: str, os_url: str, os_backend: OpenSearchBackend) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=pg_dsn,  # type: ignore[arg-type]
        opensearch_url=os_url,
        opensearch_alias=os_backend.alias,
    )


def doc_count(client: OpenSearch, index: str) -> Any:
    client.indices.refresh(index=index)
    return client.count(index=index)["count"]


@pytest.fixture(scope="session")
def real_embedder():  # type: ignore[no-untyped-def]
    """The REAL pinned model. Fails (never skips) with the fix if the weights are not local."""
    from contextforge.retrieval.embeddings import ModelUnavailable, OnnxEmbedder

    try:
        return OnnxEmbedder(MODEL_SPEC, Settings(_env_file=None).model_dir, threads=4)  # type: ignore[call-arg]
    except ModelUnavailable as exc:
        pytest.fail(
            f"real model unavailable ({exc}). Run once: uv run contextforge model fetch --download",
            pytrace=False,
        )


@pytest.fixture(scope="session")
def snapshot_cache():  # type: ignore[no-untyped-def]
    """Local cache of the genuine pinned documentation snapshots (read offline by the tests)."""
    from contextforge.connectors.git_docs import snapshot_dir
    from contextforge.sources import ALLOWED_GIT_DOC_SOURCES

    cache = Settings(_env_file=None).corpus_cache_dir  # type: ignore[call-arg]
    missing = [
        s.repo for s in ALLOWED_GIT_DOC_SOURCES.values() if not snapshot_dir(cache, s).is_dir()
    ]
    if missing:
        pytest.fail(
            f"genuine snapshots missing for {missing}. Run once: "
            "uv run contextforge ingest git-docs --dry-run --download",
            pytrace=False,
        )
    return cache


@pytest.fixture
def rig(
    store: RecordStore, fx_backend: OpenSearchBackend, pg_dsn: str, os_client: OpenSearch
) -> Rig:
    return Rig(store, fx_backend, pg_dsn, os_client)


@pytest.fixture
def world(store: RecordStore):  # type: ignore[no-untyped-def]
    """Clean tenancy tables + the SYNTHETIC sandbox seeded into the dedicated test database."""
    from contextforge.access.authority import AccessAuthority
    from contextforge.sandbox import simulator

    store.conn.execute(
        "TRUNCATE access_audit, sessions, group_members, groups, principals, tenants CASCADE"
    )
    access = AccessAuthority(store.conn)
    simulator.seed(store, access)
    return access
