"""The SYNTHETIC sandbox through the REAL pinned embedding model, real OpenSearch and PostgreSQL.

Natural-language queries (no keyword overlap needed) exercise vector and hybrid retrieval with real
vectors; every result is still verified against the authority and authorization is unchanged.
"""

from __future__ import annotations

from typing import Any

import pytest
from opensearchpy import OpenSearch

from contextforge.access.authority import AccessAuthority
from contextforge.db.store import RecordStore
from contextforge.retrieval.service import EmbedderProvider
from contextforge.sandbox import catalog
from contextforge.search.opensearch_backend import OpenSearchBackend
from tests.integration.rig import Rig
from tests.integration.test_verified_retrieval import ACME, GLOBEX, Online

pytestmark = pytest.mark.integration


@pytest.fixture
def real_online(
    store: RecordStore, world: AccessAuthority, os_backend: OpenSearchBackend, pg_dsn: str,
    os_client: OpenSearch, os_url: str, real_embedder: Any,
) -> Online:  # fmt: skip
    rig = Rig(store, os_backend, pg_dsn, os_client)
    provider = EmbedderProvider(lambda: real_embedder)
    stats = rig.worker(provider=provider, batch=50).drain()
    assert stats.dead == 0 and stats.done >= len(catalog.DOCS)
    os_backend.refresh()
    o = Online(rig, world, os_url)
    # `Online` builds its app with the FIXTURE provider; rebuild it with the real model.
    from fastapi.testclient import TestClient

    from contextforge.api.app import create_app
    from contextforge.config import Settings

    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, database_url=pg_dsn, opensearch_url=os_url,
        opensearch_alias=os_backend.alias, max_result_limit=100, max_result_window=100,
    )  # fmt: skip
    o.client = TestClient(
        create_app(settings, backend=os_backend, embedders=provider, authority=o.gate),
        raise_server_exceptions=False,
    )
    return o


@pytest.mark.parametrize("mode", ["vector", "hybrid"])
def test_natural_language_retrieval_respects_access_with_real_embeddings(
    real_online: Online, mode: str
) -> None:
    o = real_online
    q = "how do we undo a bad release?"  # paraphrase of the deployment runbook
    alice = o.names(ACME, "alice", q=q, mode=mode)
    dana = o.names(ACME, "dana", q=q, mode=mode)
    assert alice[0] == "eng/deploy-runbook" or "eng/deploy-runbook" in alice[:3]
    assert "eng/deploy-runbook" in dana  # tenant-visible
    outage = "what caused the cache cluster quorum loss after the certificate rotation?"
    a = o.names(ACME, "alice", q=outage, mode=mode)
    d = o.names(ACME, "dana", q=outage, mode=mode)
    b = o.names(ACME, "bob", q=outage, mode=mode)
    assert a[0] == "incident/2026-04-cache-outage"  # alice is in incident-response
    assert "incident/2026-04-cache-outage" not in d and "incident/2026-04-cache-outage" not in b
    g = o.names(GLOBEX, "alice", q=outage, mode=mode)
    assert "incident/2026-04-cache-outage" not in g  # other tenant, same first name
    # every returned name is in the persona's allowed set (zero violations)
    for tenant, pid, got in ((ACME, "alice", a), (ACME, "dana", d), (ACME, "bob", b)):
        spec = next(t for t in catalog.TENANTS if t.tenant_id == tenant)
        assert set(got) <= {x.name for x in catalog.DOCS if catalog.can_read(x, spec, pid)}


def test_context_api_with_real_vectors_is_budgeted_cited_and_scoped(real_online: Online) -> None:
    o = real_online
    r = o.client.post(
        "/v1/sandbox/context",
        json={
            "query": "what is blocking the scheduler queue migration?",
            "mode": "hybrid",
            "token_budget": 1500,
        },
        headers={"Authorization": f"Bearer {o.token(ACME, 'bob')}"},
    )
    assert r.status_code == 200
    b = r.json()
    assert b["budget"]["used"] <= 1500 and b["mode_served"] == "hybrid" and b["degraded"] is None
    assert (
        b["evidence"][0]["citation"]["source_id"] == "sandbox_ticket:atlas/142"
    )  # bob: project-atlas
    assert all(e["citation"]["synthetic"] for e in b["evidence"])
    assert "atlas/150" not in r.text  # alice's private notes
