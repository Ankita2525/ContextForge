"""Codex independent Phase 4 gate: hidden-candidate cap metadata (real stores).

Synthetic records and fixture vectors only; dedicated test database and disposable index.
"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from contextforge.access.authority import AccessAuthority
from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.domain import AccessModel, RecordDraft, SourceType, Visibility
from contextforge.retrieval.service import EmbedderProvider
from tests.fakes import FixtureEmbedder
from tests.integration.rig import Rig


@pytest.mark.parametrize("mode", ("bm25", "vector", "hybrid"))
def test_stale_denied_candidates_cannot_change_bounded_metadata(
    rig: Rig, world: AccessAuthority, os_url: str, mode: str
) -> None:
    tenant = "codex-cap-review"
    world.ensure_tenant(tenant, "Synthetic review tenant")
    world.ensure_principal(tenant, "reader", "Synthetic reader")
    ts = datetime(2026, 1, 1, tzinfo=UTC)
    drafts = [
        RecordDraft(
            source_id=f"sandbox_doc:review/{i}",
            source_key="sandbox:codex-cap-review",
            source_type=SourceType.SANDBOX_DOC,
            source_url=f"https://sandbox.contextforge.invalid/review/{i}",
            title="Synthetic deployment rollback",
            content="Synthetic deployment rollback guide for a controlled test.",
            source_updated_at=ts,
            source_version="sandbox-rev-1",
            corpus_id=tenant,
            visibility=Visibility.TENANT,
            repository_license_spdx="LicenseRef-synthetic-sandbox",
            repository_license_url="https://sandbox.contextforge.invalid/LICENSE",
            attribution="SYNTHETIC test only",
        )
        for i in range(10)
    ]
    for d in drafts:
        rig.store.apply(d)
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=rig.dsn,  # type: ignore[arg-type]
        opensearch_url=os_url,
        opensearch_alias=rig.backend.alias,
        candidate_depth=10,
        max_result_limit=10,
        max_result_window=10,
    )
    client = TestClient(
        create_app(cfg, backend=rig.backend, embedders=EmbedderProvider(FixtureEmbedder)),
        raise_server_exceptions=False,
    )
    headers = {"Authorization": f"Bearer {world.issue_session(tenant, 'reader', 3600).token}"}
    for d in drafts[1:]:
        rig.store.apply(
            RecordDraft.model_validate(
                {
                    **d.model_dump(),
                    "visibility": Visibility.RESTRICTED,
                    "access_model": AccessModel.ACL,
                    "acl_principals": [],
                    "source_updated_at": ts + timedelta(hours=1),
                    "source_version": "sandbox-rev-2",
                }
            )
        )

    def query() -> tuple[bool, bool]:
        s = client.get(
            "/v1/sandbox/search",
            headers=headers,
            params={
                "q": "deployment rollback",
                "mode": mode,
            },
        )
        c = client.post(
            "/v1/sandbox/context",
            headers=headers,
            json={
                "query": "deployment rollback",
                "mode": mode,
                "max_items": 1,
                "token_budget": 1000,
            },
        )
        assert s.status_code == c.status_code == 200
        assert [hit["source_id"] for hit in s.json()["results"]] == [drafts[0].source_id]
        assert [item["citation"]["source_id"] for item in c.json()["evidence"]] == [
            drafts[0].source_id
        ]
        return s.json()["results_bounded"], c.json()["incomplete"]

    stale = query()  # 9 stale tenant-visible index candidates are denied by authority
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    current = query()  # same current authority; index now prefilters the 9 denied documents
    assert stale == current, "hidden candidates changed client-visible metadata"
