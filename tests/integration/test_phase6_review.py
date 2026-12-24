"""Independent Phase 6 adversarial gates; disposable DBs and indexes only."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from opensearchpy import OpenSearch
from pydantic import SecretStr

from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.db.store import RecordStore
from contextforge.profile import BuildRefused, build_public_from, verify_public_index
from contextforge.retrieval.service import EmbedderProvider
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.sources import RIGHTS_LOCAL_ONLY
from tests.fakes import FixtureEmbedder
from tests.helpers import make_doc_stored, make_stored
from tests.integration.rig import Rig
from tests.integration.test_public_profile import locked as locked
from tests.integration.test_public_profile import public_dsn as public_dsn


def test_filtered_alias_cannot_hide_physical_issue_documents(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    pub = make_doc_stored(1, "Public", "approved doc", repo="fastapi/fastapi")
    issue = make_stored(7, "Synthetic issue", "ISSUE-CANARY")
    os_backend.index_records([pub, issue])
    os_backend.refresh()
    os_client.indices.put_alias(
        index=os_backend.index_name,
        name=os_backend.alias,
        body={"filter": {"term": {"source_type": "doc_section"}}},
    )
    assert os_client.count(index=os_backend.index_name)["count"] == 2
    assert os_client.count(index=os_backend.alias)["count"] == 1
    assert verify_public_index(os_client, os_backend.alias)


def test_index_verifier_rejects_unallowlisted_documentation(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    os_backend.index_records([make_doc_stored(2, "Unapproved", "canary", repo="example/docs")])
    os_backend.refresh()
    assert verify_public_index(os_client, os_backend.alias)


def test_index_verifier_rejects_unreviewed_rights(
    os_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    rec = make_doc_stored(1, "Unapproved", "canary", repo="fastapi/fastapi")
    rec = rec.model_copy(
        update={
            "draft": rec.draft.model_copy(
                update={"extra": {**rec.draft.extra, "rights_status": RIGHTS_LOCAL_ONLY}}
            )
        }
    )
    os_backend.index_records([rec])
    os_backend.refresh()
    assert verify_public_index(os_client, os_backend.alias)


def test_locked_authority_rejects_unreviewed_rights(locked: Any) -> None:
    d = make_doc_stored(1, "Unapproved", "canary", repo="fastapi/fastapi").draft
    d = d.model_copy(update={"extra": {**d.extra, "rights_status": RIGHTS_LOCAL_ONLY}})
    with pytest.raises(psycopg.errors.CheckViolation):
        RecordStore(locked).apply(d)


def test_build_refuses_noncompliant_target_before_writing(
    store: RecordStore, pg_dsn: str, locked: Any
) -> None:
    store.apply(make_doc_stored(1, "Approved", "canary", repo="fastapi/fastapi").draft)
    locked.execute("ALTER TABLE records DROP CONSTRAINT records_public_profile_only")
    with pytest.raises(BuildRefused):
        build_public_from(pg_dsn, locked)
    assert locked.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 0


@pytest.mark.parametrize("mode", ["bm25", "vector", "hybrid"])
@pytest.mark.parametrize("endpoint", ["search", "context"])
def test_running_public_api_does_not_serve_ineligible_data_after_startup(
    public_dsn: str,
    locked: Any,
    fx_backend: OpenSearchBackend,
    os_client: OpenSearch,
    os_url: str,
    mode: str,
    endpoint: str,
) -> None:
    store = RecordStore(locked)
    store.apply(
        make_doc_stored(1, "Approved", "approved documentation", repo="fastapi/fastapi").draft
    )
    rig = Rig(store, fx_backend, public_dsn, os_client)
    rig.worker(batch=20).drain()
    fx_backend.refresh()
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
    app = create_app(cfg, backend=fx_backend, embedders=EmbedderProvider(lambda: FixtureEmbedder()))
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/readyz").status_code == 200
    # Deliberately simulate a failed/bypassed storage guard in the disposable database.
    locked.execute("ALTER TABLE records DROP CONSTRAINT records_public_profile_only")
    d = make_doc_stored(
        2, "REVIEW-CANARY", "uniquerightsreviewcanary", repo="fastapi/fastapi"
    ).draft
    d = d.model_copy(update={"extra": {**d.extra, "rights_status": RIGHTS_LOCAL_ONLY}})
    store.apply(d)
    rig.worker(batch=20).drain()
    fx_backend.refresh()
    assert client.get("/readyz").status_code == 503
    if endpoint == "search":
        res = client.get(
            "/v1/public/search", params={"q": "uniquerightsreviewcanary", "mode": mode}
        )
    else:
        res = client.post(
            "/v1/public/context",
            json={"query": "uniquerightsreviewcanary", "mode": mode, "token_budget": 2000},
        )
    assert res.status_code in (200, 503)
    assert "REVIEW-CANARY" not in res.text
