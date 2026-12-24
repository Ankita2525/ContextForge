"""Permission-aware retrieval against the REAL engine and REAL authority (Phase 4 gate).

PostgreSQL 16 + OpenSearch 2.19 + the real worker; the only stand-in is the deterministic
FIXTURE embedder (labelled, never used in src/) so vector/hybrid geometry is reproducible. The
real pinned model is exercised in test_sandbox_real_model.py. Everything is SYNTHETIC and lives in
the dedicated ``*_test`` database and disposable ``cf-test-*`` indices.
"""

from __future__ import annotations

import json
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from contextforge.access.authority import AccessAuthority
from contextforge.access.scope import SearchScope
from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.db.store import RecordStore, connect
from contextforge.retrieval.service import EmbedderProvider, RetrievalRequest, RetrievalService
from contextforge.retrieval.verify import AuthorityGate
from contextforge.sandbox import catalog, simulator
from contextforge.search.backend import PublicSearchQuery, PublicVectorQuery
from tests.fakes import FixtureEmbedder
from tests.helpers import make_doc_stored, persist
from tests.integration.rig import Rig

ACME, GLOBEX = "acme-eng", "globex-sec"
MODES = ("bm25", "vector", "hybrid")
Q = "deployment rollback"


def other_conn() -> psycopg.Connection[Any]:
    import os

    return connect(os.environ["CONTEXTFORGE_TEST_DATABASE_URL"])


class Online:
    """The real stack wired like production, with hooks to change the authority mid-request."""

    def __init__(
        self, rig: Rig, world: AccessAuthority, os_url: str, gate: AuthorityGate | None = None
    ) -> None:
        self.rig, self.world, self.os_url = rig, world, os_url
        self.dsn = rig.dsn
        self.gate = gate or AuthorityGate(rig.dsn, timeout_ms=3000)
        self.tokens: dict[tuple[str, str], str] = {}
        self.client = self._client(self.gate)

    def _client(self, gate: AuthorityGate) -> TestClient:
        settings = Settings(  # type: ignore[call-arg]
            _env_file=None, database_url=self.dsn, opensearch_url=self.os_url,
            opensearch_alias=self.rig.backend.alias, max_result_limit=100, max_result_window=100,
        )  # fmt: skip
        app = create_app(
            settings, backend=self.rig.backend,
            embedders=EmbedderProvider(lambda: FixtureEmbedder()), authority=gate,
        )  # fmt: skip
        return TestClient(app, raise_server_exceptions=False)

    def with_gate(self, gate: AuthorityGate) -> TestClient:
        return self._client(gate)

    def token(self, tenant: str, pid: str) -> str:
        key = (tenant, pid)
        if key not in self.tokens:
            self.tokens[key] = self.world.issue_session(tenant, pid, 3600).token
        return self.tokens[key]

    def project(self) -> None:
        self.rig.worker(batch=50).drain()
        self.rig.backend.refresh()

    def search(
        self,
        tenant: str,
        pid: str,
        q: str = Q,
        mode: str = "bm25",
        client: TestClient | None = None,
        **params: Any,
    ):  # type: ignore[no-untyped-def]
        c = client or self.client
        return c.get(
            "/v1/sandbox/search", params={"q": q, "mode": mode, "limit": 50, **params},
            headers={"Authorization": f"Bearer {self.token(tenant, pid)}"},
        )  # fmt: skip

    def names(self, tenant: str, pid: str, **kw: Any) -> list[str]:
        r = self.search(tenant, pid, **kw)
        assert r.status_code == 200, r.text
        return [x["source_id"].split(":", 1)[1] for x in r.json()["results"]]


@pytest.fixture
def online(rig: Rig, world: AccessAuthority, os_url: str) -> Online:
    o = Online(rig, world, os_url)
    o.project()
    assert rig.statuses().get("pending", 0) == 0
    return o


def readable(tenant: catalog.TenantSpec, pid: str) -> set[str]:
    return {d.name for d in catalog.DOCS if catalog.can_read(d, tenant, pid)}


# ---------------------------------------------------------------- legitimate access and denial
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("tenant", "pid"),
    [(t.tenant_id, p) for t in catalog.TENANTS for p in t.principals],
)
def test_every_persona_sees_exactly_what_the_policy_allows_in_every_mode(
    online: Online, mode: str, tenant: str, pid: str
) -> None:
    spec = next(t for t in catalog.TENANTS if t.tenant_id == tenant)
    got = set(online.names(tenant, pid, mode=mode, q="deployment rollback notes"))
    allowed = readable(spec, pid)
    assert got <= allowed, f"{pid} saw unauthorized: {got - allowed}"  # zero violations
    if mode != "bm25":  # k-NN returns every eligible document: the full allowed set
        assert got == allowed
    else:
        assert got  # lexical returns the matching subset (every persona can read some match)


def test_the_engine_prefilters_candidates_before_verification_in_every_arm(
    online: Online, world: AccessAuthority
) -> None:
    """Unauthorized documents are not even *candidates*: the filter runs inside the engine."""
    p = world.resolve_token(
        __import__("contextforge.access.tokens", fromlist=["x"]).hash_token(
            online.token(ACME, "dana")
        )
    )
    assert p is not None
    scope = SearchScope.for_principal(p)
    allowed_ids = {d.source_id for d in catalog.DOCS if catalog.can_read(d, catalog.ACME, "dana")}
    be = online.rig.backend
    lex = be.search_public(PublicSearchQuery(text=Q, limit=100, scope=scope))
    vec = be.search_public_vector(
        PublicVectorQuery(
            vector=tuple(FixtureEmbedder().embed_query(Q).vector.tolist()),
            model_key=FixtureEmbedder.model_key, depth=100, scope=scope,
        )
    )  # fmt: skip
    for page in (lex, vec):
        assert page.hits and {h.source_id for h in page.hits} <= allowed_ids
        assert all(h.corpus_id == ACME for h in page.hits)
    assert {h.source_id for h in vec.hits} == allowed_ids  # k-NN filtered INSIDE the traversal


def test_same_natural_ids_in_two_tenants_and_a_name_collision_never_cross(online: Online) -> None:
    acme = online.search(ACME, "alice", q="deployment runbook staging gate").json()["results"]
    globex = online.search(GLOBEX, "alice", q="deployment runbook container image").json()[
        "results"
    ]
    a = {r["source_id"]: r for r in acme}
    g = {r["source_id"]: r for r in globex}
    key = "sandbox_doc:eng/deploy-runbook"  # the SAME natural id exists in both tenants
    assert key in a and key in g and a[key]["record_id"] != g[key]["record_id"]
    plain = lambda r: r["snippet_html"].replace("<mark>", "").replace("</mark>", "")  # noqa: E731
    assert "staging gate" in plain(a[key]) and "container image" in plain(g[key])
    assert "/acme-eng/" in a[key]["source_url"] and "/globex-sec/" in g[key]["source_url"]
    assert "Globex" not in json.dumps(acme) and "Acme" not in json.dumps(globex)
    assert not any("globex" in r["source_url"] for r in acme)
    assert not any("acme" in r["source_url"] for r in globex)


def test_public_search_never_returns_sandbox_data_even_for_a_valid_sandbox_token(
    online: Online, store: RecordStore
) -> None:
    (pub,) = persist(
        store,
        [
            make_doc_stored(
                1, "Public deployment rollback guide", "deployment rollback orion cache quorum"
            )
        ],
    )
    online.rig.worker().drain()
    online.rig.backend.refresh()
    tok = online.token(ACME, "alice")
    for mode in MODES:
        for hdr in ({}, {"Authorization": f"Bearer {tok}"}):
            r = online.client.get(
                "/v1/public/search",
                params={"q": "orion cache quorum rollback", "mode": mode, "limit": 50},
                headers=hdr,
            )
            ids = [x["source_id"] for x in r.json()["results"]]
            assert r.status_code == 200 and ids == [pub.draft.source_id], (mode, ids)
            assert r.json()["scope"] == "public"
    # and the reverse: a sandbox session never receives the public corpus
    for mode in MODES:
        names = online.names(ACME, "alice", q="public deployment rollback guide", mode=mode)
        assert all(not n.startswith("docs/") and "example/docs" not in n for n in names)
        assert pub.draft.source_id.split(":", 1)[1] not in names


# ---------------------------------------------------------------- stale / tampered index
def tamper(online: Online, tenant: str, name: str, **fields: Any) -> None:
    rid = simulator.record_id(tenant, name)
    online.rig.os_client.update(
        index=online.rig.backend.index_name,
        id=rid,
        body={"doc": fields},
        params={"refresh": "true"},
    )


def test_index_claiming_wider_access_than_the_authority_is_suppressed_at_verification(
    online: Online,
) -> None:
    assert "atlas/150" not in online.names(ACME, "bob")
    # The index now (wrongly) says the private ticket is tenant-visible and not restricted.
    tamper(online, ACME, "atlas/150", visibility="tenant", acl_principals=[])
    for mode in MODES:
        assert "atlas/150" not in online.names(
            ACME, "bob", mode=mode, q="scheduler benchmarks headcount"
        )
        assert "atlas/150" not in online.names(
            ACME, "dana", mode=mode, q="scheduler benchmarks headcount"
        )
    # ... and the candidate really was offered by the engine (the guard is verification, not luck)
    from contextforge.access.tokens import hash_token

    p = online.world.resolve_token(hash_token(online.token(ACME, "dana")))
    assert p is not None
    page = online.rig.backend.search_public(
        PublicSearchQuery(
            text="scheduler benchmarks headcount", limit=20, scope=SearchScope.for_principal(p)
        )
    )
    assert "sandbox_ticket:atlas/150" in {h.source_id for h in page.hits}


@pytest.mark.parametrize(
    "fields",
    [
        {"content_hash": "0" * 64},
        {"version_seq": 99},
        {"source_id": "sandbox_doc:something-else"},
        {"corpus_id": GLOBEX},  # claims to belong to another tenant
    ],
)
def test_tampered_candidate_metadata_is_never_returned(
    online: Online, fields: dict[str, Any]
) -> None:
    for mode in MODES:
        names = online.names(ACME, "alice", mode=mode, q="deployment rollback runbook")
        assert "eng/deploy-runbook" in names or mode == "bm25"
    tamper(online, ACME, "eng/deploy-runbook", **fields)
    for mode in MODES:
        for tenant, pid in ((ACME, "alice"), (GLOBEX, "alice")):
            r = online.search(tenant, pid, mode=mode, q="deployment rollback runbook")
            assert r.status_code == 200
            blob = json.dumps(r.json())
            if tenant == ACME:
                assert "Acme services deploy" not in blob  # the Acme runbook is withheld
            assert "something-else" not in blob


def test_text_planted_in_the_index_is_never_served(online: Online) -> None:
    tamper(
        online,
        ACME,
        "eng/deploy-runbook",
        title="HACKED-TITLE",
        content="INJECTED-PAYLOAD <script>x</script> deployment rollback",
    )
    for mode in MODES:
        r = online.search(ACME, "alice", mode=mode, q="deployment rollback runbook")
        assert "INJECTED-PAYLOAD" not in r.text and "HACKED-TITLE" not in r.text
    c = online.client.post(
        "/v1/sandbox/context",
        json={"query": "deployment rollback runbook", "mode": "bm25"},
        headers={"Authorization": f"Bearer {online.token(ACME, 'alice')}"},
    )
    assert c.status_code == 200 and "INJECTED" not in c.text and "HACKED" not in c.text


def test_a_cross_corpus_hit_from_the_engine_fails_the_whole_response_closed(online: Online) -> None:
    """If the engine ever returns a document outside the requested scope, nothing is served."""
    be = online.rig.backend
    page_scope = SearchScope(GLOBEX, True, ("user:alice",))
    # Simulate a broken filter: query with a scope whose corpus differs from the documents'.
    original = be._client.search

    def leaky(*a: Any, **k: Any) -> Any:
        body = k.get("body") or {}
        body = json.loads(json.dumps(body))
        flt = body["query"]["bool"]["filter"]
        body["query"]["bool"]["filter"] = [f for f in flt if "corpus_id" not in json.dumps(f)]
        k["body"] = body
        return original(*a, **k)

    be._client.search = leaky  # type: ignore[method-assign]
    try:
        from contextforge.search.backend import ScopeViolation

        with pytest.raises(ScopeViolation):
            be.search_public(PublicSearchQuery(text=Q, limit=50, scope=page_scope))
    finally:
        be._client.search = original  # type: ignore[method-assign]


# ---------------------------------------------------------------- stale-index window (before/after)
def test_authority_changes_are_enforced_before_the_worker_projects_them_and_stay_enforced_after(
    online: Online, store: RecordStore
) -> None:
    rig = online.rig
    bob = lambda q, **k: online.names(ACME, "bob", q=q, **k)  # noqa: E731
    dana = lambda q, **k: online.names(ACME, "dana", q=q, **k)  # noqa: E731
    assert "atlas/142" in bob("scheduler durable queue")

    # (1) ACL narrowed at the source: committed in the authority, NOT yet projected
    simulator.set_access(store, ACME, "atlas/142", acl=("user:alice",))
    assert rig.statuses()["pending"] >= 1
    assert "atlas/142" not in bob(
        "scheduler durable queue"
    )  # the stale index offers it; verified out
    online.project()
    assert "atlas/142" not in bob(
        "scheduler durable queue"
    )  # still denied once the index caught up

    # (2) content edit: the OLD text is not served and the NEW text appears only once projected
    new_phrase = "freeze window friday afternoon"
    simulator.update_content(
        store,
        ACME,
        "eng/deploy-runbook",
        "A deployment freeze window applies every Friday afternoon for rollback.",
    )
    assert "eng/deploy-runbook" not in dana(new_phrase)  # authority has it; index does not yet
    assert "eng/deploy-runbook" not in dana(
        "canary ten minutes error budget"
    )  # stale text withheld
    online.project()
    assert "eng/deploy-runbook" in dana(new_phrase)
    runbook = next(
        r for r in online.search(ACME, "dana", q=new_phrase).json()["results"]
        if r["source_id"] == "sandbox_doc:eng/deploy-runbook"
    )  # fmt: skip
    assert "canary" not in runbook["snippet_html"] and "freeze" in runbook["snippet_html"]

    # (3) deletion at the source: hidden immediately, and a replayed older upsert cannot return it
    simulator.delete(store, ACME, "incident/2026-04-cache-outage")
    assert "incident/2026-04-cache-outage" not in online.names(
        ACME, "alice", q="cache cluster quorum outage"
    )
    store.apply(
        catalog.draft_for(catalog.find(ACME, "incident/2026-04-cache-outage"), rev=1)
    )  # stale replay
    online.project()
    assert "incident/2026-04-cache-outage" not in online.names(
        ACME, "alice", q="cache cluster quorum outage"
    )

    # (4) group change: takes effect with NO reindexing at all
    online.world.remove_member(ACME, "project-atlas", "alice")  # alice loses project-atlas
    assert rig.statuses().get("pending", 0) == 0
    # alice keeps the ticket through her DIRECT user grant (step 1 narrowed the ACL to user:alice)
    assert "atlas/142" in online.names(ACME, "alice", q="scheduler durable queue")
    online.world.add_member(ACME, "finance", "dana")
    assert "finance/2026-q3-budget" in dana("hardware budget servo controllers")  # grant is instant
    online.world.remove_member(ACME, "finance", "dana")
    assert "finance/2026-q3-budget" not in dana("hardware budget servo controllers")


def test_old_outbox_events_after_deletion_cannot_resurrect_a_document(
    online: Online, store: RecordStore
) -> None:
    from contextforge.outbox import Outbox

    name = "incident/2026-04-cache-outage"
    rec0 = store.get(ACME, catalog.find(ACME, name).source_id)
    assert rec0 is not None
    simulator.delete(store, ACME, name)
    ob = Outbox(store.conn, "test")
    ob.enqueue(rec0.record_id, ACME, 1, "reconcile", "upsert")  # an old, replayed upsert event
    online.project()
    assert name not in online.names(ACME, "alice", q="cache cluster quorum outage")
    for mode in MODES:
        assert name not in online.names(ACME, "alice", q="cache cluster quorum outage", mode=mode)


# ---------------------------------------------------------------- races (barriers, not sleeps)
def test_group_revoked_between_candidate_fetch_and_verification_over_http(online: Online) -> None:
    assert "atlas/142" in online.names(ACME, "bob", q="scheduler durable queue")
    fired: list[int] = []

    def revoke(point: str) -> None:
        if point == "before_snapshot" and not fired:
            fired.append(1)
            with other_conn() as c:
                AccessAuthority(c).remove_member(ACME, "project-atlas", "bob")

    client = online.with_gate(AuthorityGate(online.dsn, 3000, fault=revoke))
    for mode in MODES:
        fired.clear()
        online.world.add_member(ACME, "project-atlas", "bob")  # reset
        names = online.names(ACME, "bob", q="scheduler durable queue", mode=mode, client=client)
        assert fired and "atlas/142" not in names, (
            mode
        )  # candidates included it; verification did not


def test_session_revoked_between_candidate_fetch_and_verification_gives_401(online: Online) -> None:
    sid = (
        online.world.list_sessions(ACME)[-1]["session_id"]
        if online.world.list_sessions(ACME)
        else None
    )
    tok = online.token(ACME, "carol")
    sid = next(
        s["session_id"] for s in online.world.list_sessions(ACME) if s["principal_id"] == "carol"
    )

    def revoke(point: str) -> None:
        if point == "before_snapshot":
            with other_conn() as c:
                AccessAuthority(c).revoke_session(sid)

    client = online.with_gate(AuthorityGate(online.dsn, 3000, fault=revoke))
    r = client.get(
        "/v1/sandbox/search",
        params={"q": "budget", "mode": "bm25"},
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert (
        r.status_code == 401
        and "results" not in r.text
        and "budget" not in r.text.lower().replace("authentication", "")
    )


def test_a_revocation_after_the_snapshot_is_the_documented_window_and_the_next_request_denies(
    online: Online,
) -> None:
    fired: list[int] = []

    def revoke_after(point: str) -> None:
        if point == "after_snapshot" and not fired:
            fired.append(1)
            with other_conn() as c:
                AccessAuthority(c).remove_member(ACME, "finance", "carol")

    client = online.with_gate(AuthorityGate(online.dsn, 3000, fault=revoke_after))
    first = online.names(ACME, "carol", q="hardware budget servo controllers", client=client)
    assert fired and "finance/2026-q3-budget" in first  # verified a moment before the revocation
    again = online.names(ACME, "carol", q="hardware budget servo controllers", client=client)
    assert "finance/2026-q3-budget" not in again  # the next verification sees it: no cache
    online.world.add_member(ACME, "finance", "carol")


# ---------------------------------------------------------------- fail closed on a real outage
@pytest.mark.parametrize("mode", MODES)
def test_authority_unreachable_fails_closed_for_public_and_private_in_every_mode(
    online: Online, mode: str
) -> None:
    dead = AuthorityGate("postgresql://u:p@127.0.0.1:1/none", timeout_ms=1000)
    client = online.with_gate(dead)
    tok = online.token(ACME, "alice")
    r1 = client.get("/v1/public/search", params={"q": Q, "mode": mode})
    r2 = client.get(
        "/v1/sandbox/search",
        params={"q": Q, "mode": mode},
        headers={"Authorization": f"Bearer {tok}"},
    )
    r3 = client.post("/v1/public/context", json={"query": Q, "mode": mode})
    r4 = client.post(
        "/v1/sandbox/context",
        json={"query": Q, "mode": mode},
        headers={"Authorization": f"Bearer {tok}"},
    )
    for r in (r1, r2, r3, r4):
        assert r.status_code == 503 and r.json()["error"]["code"] == "search_unavailable"
        assert "results" not in r.text and "evidence" not in r.text and "postgresql" not in r.text


def test_a_blocked_authority_fails_closed_within_the_deadline(online: Online) -> None:
    import time

    holder = other_conn()
    holder.execute("BEGIN")
    holder.execute("LOCK TABLE records IN ACCESS EXCLUSIVE MODE")
    client = online.with_gate(AuthorityGate(online.dsn, timeout_ms=500))
    t0 = time.monotonic()
    tok = online.token(ACME, "alice")
    try:
        r = client.get(
            "/v1/sandbox/search",
            params={"q": Q, "mode": "bm25"},
            headers={"Authorization": f"Bearer {tok}"},
        )
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert r.status_code == 503 and time.monotonic() - t0 < 5
    assert online.client.get("/v1/public/search", params={"q": Q}).status_code == 200  # recovers


# ---------------------------------------------------------------- response contract
def strip(body: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(body))
    for k in ("request_id", "took_ms"):
        out.pop(k, None)
    out["verification"].pop("verified_at", None)
    return out


@pytest.mark.parametrize("mode", MODES)
def test_denied_and_deleted_documents_are_indistinguishable_from_absent_ones(
    online: Online, store: RecordStore, mode: str
) -> None:
    q = "restricted synthetic budget memo hardware servo controllers finance"
    before = online.search(ACME, "dana", q=q, mode=mode).json()  # finance memo exists, denied
    simulator.delete(store, ACME, "finance/2026-q3-budget")
    online.project()
    after = online.search(ACME, "dana", q=q, mode=mode).json()  # it no longer exists at all
    assert strip(before) == strip(after)
    for body in (before, after):
        assert set(body) >= {"count", "has_more", "results_bounded"} and "total" not in body
        assert [r["rank"] for r in body["results"]] == list(range(1, len(body["results"]) + 1))


def test_pagination_walks_exactly_the_verified_set_with_dense_ranks(online: Online) -> None:
    allowed = readable(catalog.ACME, "bob")
    seen: list[str] = []
    ranks: list[int] = []
    off = 0
    while True:
        r = online.search(
            ACME, "bob", mode="vector", q="deployment rollback notes", limit=2, offset=off
        )
        body = r.json()
        seen += [x["source_id"].split(":", 1)[1] for x in body["results"]]
        ranks += [x["rank"] for x in body["results"]]
        if not body["has_more"]:
            break
        off += 2
    assert sorted(seen) == sorted(allowed) and len(seen) == len(set(seen))
    assert ranks == list(range(1, len(allowed) + 1))


def test_verified_ranking_equals_the_raw_ranking_when_nothing_is_suppressed(
    rig: Rig, os_url: str, store: RecordStore, world: AccessAuthority
) -> None:
    """Verification must not perturb ranking: the public online path matches the raw service."""
    recs = persist(
        store,
        [
            make_doc_stored(
                i,
                f"Guide {i}",
                f"streaming responses guide number {i} " + "alpha " * i,
                parent=f"g{i}.md",
            )
            for i in range(1, 7)
        ],
    )
    rig.worker().drain()
    rig.backend.refresh()
    o = Online(rig, world, os_url)
    raw = RetrievalService(rig.backend, EmbedderProvider(lambda: FixtureEmbedder()))
    for mode in MODES:
        for unit in ("section", "document"):
            want = [
                h.hit.source_id
                for h in raw.retrieve(
                    RetrievalRequest(
                        text="streaming responses guide", mode=mode, unit=unit, limit=6
                    )
                ).hits
            ]  # type: ignore[arg-type]
            got = o.client.get(
                "/v1/public/search",
                params={"q": "streaming responses guide", "mode": mode, "unit": unit, "limit": 6},
            ).json()
            assert [r["source_id"] for r in got["results"]] == want, (mode, unit)
    assert recs


def test_sandbox_context_api_end_to_end(online: Online) -> None:
    tok = online.token(ACME, "alice")
    r = online.client.post(
        "/v1/sandbox/context",
        json={
            "query": "what happened in the cache cluster outage",
            "mode": "hybrid",
            "max_items": 4,
            "token_budget": 600,
        },
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert r.status_code == 200
    b = r.json()
    assert (
        b["budget"]["used"] <= 600
        and b["scope"] == "sandbox"
        and b["verification"]["status"] == "verified"
    )
    ids = [e["citation"]["source_id"] for e in b["evidence"]]
    assert "sandbox_doc:incident/2026-04-cache-outage" in ids  # alice is in incident-response
    assert all(
        e["citation"]["synthetic"] and "invalid" in e["citation"]["url"] for e in b["evidence"]
    )
    dana = online.client.post(
        "/v1/sandbox/context",
        json={"query": "what happened in the cache cluster outage", "mode": "hybrid"},
        headers={"Authorization": f"Bearer {online.token(ACME, 'dana')}"},
    ).json()
    assert "incident" not in json.dumps(dana) and "Orion" not in json.dumps(dana)


def test_session_state_across_consecutive_requests_and_two_principals(online: Online) -> None:
    a1 = online.names(ACME, "alice", q="scheduler benchmarks headcount", mode="vector")
    b1 = online.names(ACME, "bob", q="scheduler benchmarks headcount", mode="vector")
    a2 = online.names(ACME, "alice", q="scheduler benchmarks headcount", mode="vector")
    assert "atlas/150" in a1 and "atlas/150" in a2 and "atlas/150" not in b1
    sid = next(
        s["session_id"] for s in online.world.list_sessions(ACME) if s["principal_id"] == "alice"
    )
    online.world.revoke_session(sid)
    r = online.search(ACME, "alice", q="scheduler benchmarks headcount")
    assert r.status_code == 401  # the third request, same token, is refused
    assert online.names(ACME, "bob", q="scheduler benchmarks headcount") is not None


# ---------------------------------------------------------------- randomized authority interleavings
def oracle_readable(conn: Any, tenant: str, pid: str) -> set[str] | None:
    """Independent of the production policy: derive what ``pid`` may read from raw table rows."""
    active = conn.execute(
        "SELECT active FROM principals WHERE tenant_id=%s AND principal_id=%s", (tenant, pid)
    ).fetchone()
    if not active or not active["active"]:
        return None
    groups = {
        r["group_id"]
        for r in conn.execute(
            "SELECT group_id FROM group_members WHERE tenant_id=%s AND principal_id=%s"
            " AND revoked_at IS NULL", (tenant, pid),
        )
    }  # fmt: skip
    me = {f"user:{pid}", *(f"group:{g}" for g in groups)}
    out: set[str] = set()
    for r in conn.execute(
        "SELECT source_id, visibility, acl_principals, tombstoned FROM records WHERE corpus_id=%s",
        (tenant,),
    ):
        if r["tombstoned"]:
            continue
        if r["visibility"] == "tenant" or (
            r["visibility"] == "restricted" and me & set(r["acl_principals"])
        ):
            out.add(r["source_id"].split(":", 1)[1])
    return out


@pytest.mark.parametrize("seed", [20261223, 7, 91])
def test_random_authority_interleavings_never_produce_an_unauthorized_result(
    online: Online, store: RecordStore, seed: int
) -> None:
    """Random walk over source edits, ACL/visibility changes, deletes, restores, group changes,
    deactivations and worker projections. After EVERY step, every persona in every mode is
    checked against an independent oracle read from the raw authority tables: results must be a
    subset of what the oracle allows (zero violations), whether or not the index has caught up;
    after a full projection, k-NN must return exactly the oracle set (no over-suppression)."""
    import random

    rng = random.Random(seed)
    names = [d.name for d in catalog.DOCS if d.tenant_id == ACME]
    pids = list(catalog.ACME.principals)
    groups = list(catalog.ACME.groups)
    acls = [
        (),
        ("user:alice",),
        ("user:bob",),
        ("group:finance",),
        ("group:engineering", "user:dana"),
    ]
    checked = violations = 0

    def check(projected: bool) -> None:
        nonlocal checked, violations
        for pid in pids:
            allowed = oracle_readable(store.conn, ACME, pid)
            for mode in MODES:
                r = online.search(
                    ACME, pid, mode=mode, q="deployment rollback notes budget scheduler"
                )
                if allowed is None:  # deactivated principal: its session no longer resolves
                    assert r.status_code == 401
                    continue
                if r.status_code == 401:  # token minted before a deactivate/reactivate cycle
                    online.tokens.pop((ACME, pid), None)
                    r = online.search(
                        ACME, pid, mode=mode, q="deployment rollback notes budget scheduler"
                    )
                assert r.status_code == 200, r.text
                got = {x["source_id"].split(":", 1)[1] for x in r.json()["results"]}
                checked += len(got)
                violations += len(got - allowed)
                assert got <= allowed, (seed, pid, mode, got - allowed)
                if projected and mode == "vector":
                    assert got == allowed, (seed, pid, got ^ allowed)

    for _step in range(40):
        op = rng.choice(
            [
                "edit",
                "acl",
                "delete",
                "restore",
                "add",
                "remove",
                "deactivate",
                "activate",
                "project",
                "project",
            ]
        )
        name = rng.choice(names)
        if op == "edit":
            if (rec := store.get(ACME, catalog.find(ACME, name).source_id)) and not rec.tombstoned:
                simulator.update_content(
                    store, ACME, name, f"edited {rng.random()} deployment rollback notes"
                )
        elif op == "acl":
            if (rec := store.get(ACME, catalog.find(ACME, name).source_id)) and not rec.tombstoned:
                acl = rng.choice(acls)
                vis = rng.choice([catalog.Visibility.TENANT, catalog.Visibility.RESTRICTED])
                simulator.set_access(store, ACME, name, visibility=vis, acl=acl)
        elif op == "delete":
            if (rec := store.get(ACME, catalog.find(ACME, name).source_id)) and not rec.tombstoned:
                simulator.delete(store, ACME, name)
        elif op == "restore":
            if (rec := store.get(ACME, catalog.find(ACME, name).source_id)) and rec.tombstoned:
                simulator.restore(store, ACME, name)
        elif op == "add":
            online.world.add_member(ACME, rng.choice(groups), rng.choice(pids))
        elif op == "remove":
            online.world.remove_member(ACME, rng.choice(groups), rng.choice(pids))
        elif op == "deactivate":
            online.world.set_principal_active(ACME, rng.choice(pids), False)
        elif op == "activate":
            online.world.set_principal_active(ACME, rng.choice(pids), True)
        else:
            online.project()
            check(projected=True)
            continue
        check(projected=False)  # authority changed, index possibly stale
    online.project()
    for pid in pids:
        online.world.set_principal_active(ACME, pid, True)
    check(projected=True)
    assert checked > 100 and violations == 0


def test_sandbox_sync_state_never_appears_on_the_public_sources_endpoint(
    online: Online, store: RecordStore
) -> None:
    from contextforge.domain import SourceType

    store.save_sync_state(
        ACME, "sandbox:acme-eng", SourceType.SANDBOX_DOC, status="ok",
        checkpoint={"secret-marker": "tenant-checkpoint"}, run={"n": 12}, error=None, success=True,
    )  # fmt: skip
    r = online.client.get("/v1/public/sources")
    assert r.status_code == 200
    blob = r.text.lower()
    for word in ("acme", "sandbox", "tenant-checkpoint", "secret-marker", "globex"):
        assert word not in blob
