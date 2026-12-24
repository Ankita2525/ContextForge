"""Phase 4 closure fixes, exercised on the REAL stack (PostgreSQL + OpenSearch + worker).

Covers Codex review findings 1, 2 and 4 beyond the unit tests: bounded-window metadata with
stale/denied/deleted candidates in the public and sandbox scopes, hybrid arms whose claims
disagree (an index refresh between arms, tampered claims), the total-candidate bound, and
exception/credential safety on a real authority. Synthetic data only; disposable resources.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from contextforge.access.authority import AccessAuthority
from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.domain import RecordDraft, SourceType, Visibility
from contextforge.retrieval.service import EmbedderProvider
from contextforge.retrieval.verify import AuthorityGate, AuthorityUnavailable
from contextforge.sandbox import simulator
from contextforge.search.backend import SearchHit
from contextforge.search.opensearch_backend import OpenSearchBackend
from tests.fakes import FixtureEmbedder
from tests.helpers import make_doc_stored, persist
from tests.integration.rig import Rig

TENANT = "fix-review"
CANARY = "SYNTHETIC_UNTRUSTED_QUERY_CANARY"
FAKE_TOKEN = "cfs_" + "Zq7_-" * 8 + "abc"  # fabricated token SHAPE, never issued
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def app_for(rig: Rig, os_url: str, *, backend: Any = None, gate: AuthorityGate | None = None,
            depth: int = 10) -> TestClient:  # fmt: skip
    cfg = Settings(  # type: ignore[call-arg]
        _env_file=None, database_url=rig.dsn, opensearch_url=os_url,
        opensearch_alias=rig.backend.alias, candidate_depth=depth, max_result_limit=depth,
        max_result_window=depth,
    )  # fmt: skip
    return TestClient(
        create_app(
            cfg,
            backend=backend or rig.backend,
            embedders=EmbedderProvider(lambda: FixtureEmbedder()),
            authority=gate,
        ),
        raise_server_exceptions=False,
    )


def tenant_doc(
    i: int, vis: Visibility = Visibility.TENANT, acl: tuple[str, ...] = (), rev: int = 1
) -> RecordDraft:
    return RecordDraft(
        source_id=f"sandbox_doc:fix/{i}", source_key=f"sandbox:{TENANT}",
        source_type=SourceType.SANDBOX_DOC, source_url=f"https://sandbox.contextforge.invalid/fix/{i}",
        title="Synthetic deployment rollback", content=f"Synthetic deployment rollback guide {i}.",
        source_updated_at=T0 + timedelta(hours=rev), source_version=f"sandbox-rev-{rev}",
        corpus_id=TENANT, visibility=vis, acl_principals=acl,
        repository_license_spdx="LicenseRef-synthetic-sandbox",
        repository_license_url="https://sandbox.contextforge.invalid/LICENSE",
        attribution="SYNTHETIC test only",
    )  # fmt: skip


def seed_tenant(rig: Rig, world: AccessAuthority, n: int) -> dict[str, str]:
    world.ensure_tenant(TENANT, "Synthetic fix-review tenant")
    world.ensure_principal(TENANT, "reader", "Reader")
    for i in range(n):
        rig.store.apply(tenant_doc(i))
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    return {"Authorization": f"Bearer {world.issue_session(TENANT, 'reader', 3600).token}"}


def metadata(
    client: TestClient, headers: dict[str, str], mode: str, scope: str = "sandbox"
) -> tuple[Any, ...]:
    h = headers if scope == "sandbox" else {}
    s = client.get(
        f"/v1/{scope}/search",
        headers=h,
        params={"q": "deployment rollback", "mode": mode, "limit": 10},
    )
    c = client.post(
        f"/v1/{scope}/context",
        headers=h,
        json={"query": "deployment rollback", "mode": mode, "max_items": 10, "token_budget": 8000},
    )
    assert s.status_code == c.status_code == 200, (s.text, c.text)
    sj, cj = s.json(), c.json()
    return (
        sj["results_bounded"],
        cj["incomplete"],
        sj["has_more"],
        sj["count"],
        len(cj["evidence"]),
    )


# ---------------------------------------------------------------- finding 1
@pytest.mark.parametrize("mode", ["bm25", "vector", "hybrid"])
@pytest.mark.parametrize("how", ["acl_revoked", "deleted"])
def test_sandbox_metadata_is_identical_before_and_after_projection_and_with_no_hidden_docs(
    rig: Rig, world: AccessAuthority, os_url: str, mode: str, how: str
) -> None:
    hdr = seed_tenant(rig, world, 10)
    client = app_for(rig, os_url)
    for i in range(1, 10):  # 9 indexed candidates become hidden in the authority only
        if how == "acl_revoked":
            rig.store.apply(tenant_doc(i, Visibility.RESTRICTED, (), rev=2))
        else:
            rig.store.tombstone(TENANT, f"sandbox_doc:fix/{i}", T0 + timedelta(hours=2))
    stale = metadata(client, hdr, mode)  # window full of stale offers
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    projected = metadata(client, hdr, mode)  # index prefilters them now
    assert stale == projected == (False, False, False, 1, 1)
    # zero visible: the last one is hidden too, metadata is the all-empty shape in both states
    rig.store.apply(tenant_doc(0, Visibility.RESTRICTED, (), rev=2))
    assert metadata(client, hdr, mode) == (False, False, False, 0, 0)
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    assert metadata(client, hdr, mode) == (False, False, False, 0, 0)


@pytest.mark.parametrize("mode", ["bm25", "vector", "hybrid"])
def test_a_window_filled_by_verified_candidates_is_disclosed_and_one_short_is_not(
    rig: Rig, world: AccessAuthority, os_url: str, mode: str
) -> None:
    hdr = seed_tenant(rig, world, 10)
    client = app_for(rig, os_url)
    assert metadata(client, hdr, mode)[:2] == (True, True)  # 10 verified candidates = depth
    rig.store.apply(tenant_doc(9, Visibility.RESTRICTED, (), rev=2))
    near = metadata(client, hdr, mode)  # 9 verified + 1 stale offer: the flag must not know
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    assert near == metadata(client, hdr, mode) == (False, False, False, 9, 9)


@pytest.mark.parametrize("mode", ["bm25", "vector", "hybrid"])
def test_public_scope_metadata_ignores_stale_deleted_candidates(
    rig: Rig, world: AccessAuthority, os_url: str, mode: str
) -> None:
    recs = persist(
        rig.store,
        [
            make_doc_stored(
                i, "Public deployment rollback", "deployment rollback guide", parent=f"p{i}.md"
            )
            for i in range(10)
        ],
    )
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    client = app_for(rig, os_url)
    full = metadata(client, {}, mode, "public")
    assert full[:2] == (True, True) and full[3] == 10
    for r in recs[1:]:  # source loses 9 pages: tombstoned in the authority, index still offers them
        rig.store.tombstone("public", r.draft.source_id, datetime.now(UTC) + timedelta(days=1))
    stale = metadata(client, {}, mode, "public")
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    assert stale == metadata(client, {}, mode, "public") == (False, False, False, 1, 1)


# ---------------------------------------------------------------- finding 2 (real engine)
class ArmProxy:
    """Delegates to the real backend; lets a test act between arms or alter one arm's claims."""

    def __init__(self, inner: OpenSearchBackend) -> None:
        self._inner = inner
        self.after_vector: Callable[[], None] | None = None
        self.tweak_lexical: Callable[[SearchHit], SearchHit] | None = None
        self.tweak_vector: Callable[[SearchHit], SearchHit] | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def search_public(self, query: Any) -> Any:
        page = self._inner.search_public(query)
        if self.tweak_lexical:
            page.hits[:] = [self.tweak_lexical(h) for h in page.hits]
        return page

    def search_public_vector(self, query: Any) -> Any:
        page = self._inner.search_public_vector(query)
        if self.tweak_vector:
            page.hits[:] = [self.tweak_vector(h) for h in page.hits]
        if self.after_vector:
            self.after_vector()
        return page


def runbook_hybrid(client: TestClient, token: str) -> dict[str, Any]:
    r = client.get(
        "/v1/sandbox/search", headers={"Authorization": f"Bearer {token}"},
        params={"q": "deployment runbook staging gate", "mode": "hybrid", "limit": 20},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    return {x["source_id"]: x for x in r.json()["results"]}


def test_an_index_refresh_between_hybrid_arms_does_not_let_the_stale_arm_score(
    rig: Rig, world: AccessAuthority, os_url: str
) -> None:
    simulator.seed(rig.store, world)
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    tok = world.issue_session("acme-eng", "dana", 3600).token
    proxy = ArmProxy(rig.backend)
    client = app_for(rig, os_url, backend=proxy, depth=100)
    key = "sandbox_doc:eng/deploy-runbook"
    base = runbook_hybrid(client, tok)[key]["ranking"]
    assert base["lexical_rank"] and base["vector_rank"]  # both arms agree at version 1

    def refresh_index() -> None:  # the source changes and the index catches up AFTER the vector arm
        simulator.update_content(
            rig.store,
            "acme-eng",
            "eng/deploy-runbook",
            "Deployment runbook revised: the staging gate now needs two approvals.",
        )
        rig.worker(batch=50).drain()
        rig.backend.refresh()

    proxy.after_vector = refresh_index
    res = runbook_hybrid(client, tok)[key]
    rk = res["ranking"]
    assert rk["vector_rank"] is None and rk["vector_score"] is None  # v1 claim: stale, no score
    assert rk["lexical_rank"] is not None  # the v2 claim is valid and counted
    assert rk["fused_score"] == pytest.approx(1 / (60 + rk["lexical_rank"]))
    assert "two approvals" in res["snippet_html"]  # served text is the authority's current text


@pytest.mark.parametrize("tamper", ["version", "hash"])
@pytest.mark.parametrize("arm", ["lexical", "vector"])
def test_a_tampered_claim_in_one_arm_is_dropped_without_hiding_the_other_arm(
    rig: Rig, world: AccessAuthority, os_url: str, arm: str, tamper: str
) -> None:
    simulator.seed(rig.store, world)
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    tok = world.issue_session("acme-eng", "dana", 3600).token
    proxy = ArmProxy(rig.backend)
    client = app_for(rig, os_url, backend=proxy, depth=100)
    key = "sandbox_doc:eng/deploy-runbook"

    def bad(h: SearchHit) -> SearchHit:
        if h.source_id != key:
            return h
        from dataclasses import replace

        return (
            replace(h, version_seq=h.version_seq + 5)
            if tamper == "version"
            else replace(h, content_hash="0" * 64)
        )

    setattr(proxy, f"tweak_{arm}", bad)
    res = runbook_hybrid(client, tok)[key]
    other = "vector" if arm == "lexical" else "lexical"
    rk = res["ranking"]
    assert rk[f"{arm}_rank"] is None and rk[f"{arm}_score"] is None
    assert rk[f"{other}_rank"] is not None and rk[f"{other}_score"] is not None
    assert rk["fused_score"] == pytest.approx(1 / (60 + rk[f"{other}_rank"]))


def test_when_both_arms_are_stale_after_a_refresh_the_document_is_absent(
    rig: Rig, world: AccessAuthority, os_url: str
) -> None:
    simulator.seed(rig.store, world)
    rig.worker(batch=50).drain()
    rig.backend.refresh()
    tok = world.issue_session("acme-eng", "dana", 3600).token
    proxy = ArmProxy(rig.backend)
    client = app_for(rig, os_url, backend=proxy, depth=100)
    proxy.after_vector = lambda: simulator.update_content(
        rig.store, "acme-eng", "eng/deploy-runbook", "changed again"
    )
    assert "sandbox_doc:eng/deploy-runbook" not in runbook_hybrid(client, tok)  # both claims are v1


def test_the_total_candidate_bound_covers_all_arms_and_fails_closed(
    rig: Rig, world: AccessAuthority
) -> None:
    gate = AuthorityGate(rig.dsn, 3000)
    from contextforge.access.scope import PUBLIC_SCOPE

    def hit(i: int) -> SearchHit:
        return SearchHit(
            record_id=f"00000000-0000-0000-0000-{i:012d}", source_id=f"x{i}", source_type="doc_section",
            repo=None, title="", snippet_html="", score=1.0, source_url="https://x.invalid", source_updated_at=None,
            indexed_at=None, source_version="v", version_seq=1, repository_license_spdx="x",
            repository_license_url="https://x.invalid", attribution="x", state=None, labels=[],
        )  # fmt: skip

    ok = gate.verify(PUBLIC_SCOPE, None, [hit(i % 500) for i in range(1000)])  # 2 arms x 500
    assert ok.records == {} and ok.suppressed == 500  # unknown IDs: nothing authorized
    with pytest.raises(AuthorityUnavailable):
        gate.verify(PUBLIC_SCOPE, None, [hit(i % 500) for i in range(1001)])


# ---------------------------------------------------------------- finding 4 (real authority)
def test_a_failing_real_authority_never_leaks_query_or_credentials(
    rig: Rig, world: AccessAuthority, os_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    hdr = seed_tenant(rig, world, 3)

    def poison(point: str) -> None:
        if point == "after_snapshot":
            raise psycopg.OperationalError(f"{CANARY} {FAKE_TOKEN} password=hunter2")

    client = app_for(rig, os_url, gate=AuthorityGate(rig.dsn, 3000, fault=poison))
    r = client.get("/v1/sandbox/search", headers=hdr, params={"q": CANARY, "mode": "hybrid"})
    c = client.post("/v1/sandbox/context", headers=hdr, json={"query": CANARY, "mode": "bm25"})
    err = capsys.readouterr().err
    assert r.status_code == c.status_code == 503
    token = hdr["Authorization"].split()[1]
    for blob in (r.text, c.text, err):
        for frag in (CANARY, FAKE_TOKEN, "hunter2", token):
            assert frag not in blob
    assert "OperationalError" in err


def test_an_unexpected_error_inside_verification_is_a_generic_500_with_a_clean_log(
    rig: Rig, world: AccessAuthority, os_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    hdr = seed_tenant(rig, world, 3)

    def poison(point: str) -> None:
        if point == "before_commit":
            raise RuntimeError(f"{CANARY} {FAKE_TOKEN} {json.dumps({'q': CANARY})}")

    client = app_for(rig, os_url, gate=AuthorityGate(rig.dsn, 3000, fault=poison))
    r = client.get("/v1/sandbox/search", headers=hdr, params={"q": CANARY})
    err = capsys.readouterr().err
    assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
    for frag in (CANARY, FAKE_TOKEN, hdr["Authorization"].split()[1]):
        assert frag not in r.text and frag not in err
    assert '"exc_type": "RuntimeError"' in err and r.json()["error"]["request_id"] in err
