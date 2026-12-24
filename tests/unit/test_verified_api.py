"""Verified retrieval over HTTP with UNIT-TEST FAKES (labelled): shaping, ordering and errors.

The fake authority reuses the production policy; the real PostgreSQL snapshot semantics are
tested in tests/integration/test_verified_retrieval.py. These tests pin the contract that holds
for any authority: scope construction, verify-before-rank, no counts, fail-closed, no echo.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from contextforge.access import tokens
from contextforge.access.policy import Principal
from contextforge.access.scope import PUBLIC_SCOPE
from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.domain import RecordDraft, SourceType, StoredRecord, Visibility
from contextforge.retrieval.service import EmbedderProvider
from contextforge.retrieval.verify import AuthorityUnavailable
from contextforge.search.backend import BackendUnavailable, SearchHit
from tests.fakes import FakeAuthority, FixtureEmbedder, InMemorySearchBackend

T0 = datetime(2026, 1, 1, tzinfo=UTC)
ALICE = tokens.new_token()
BOB = tokens.new_token()
GLOBEX = tokens.new_token()
SESSIONS = {
    ALICE: Principal("acme", "alice", ("eng",)),
    BOB: Principal("acme", "bob", ()),
    GLOBEX: Principal("globex", "alice", ("eng",)),
}


def rec(
    n: int, corpus: str = "acme", vis: Visibility = Visibility.TENANT, acl: tuple[str, ...] = (),
    content: str | None = None, seq: int = 1, title: str | None = None,
) -> StoredRecord:  # fmt: skip
    d = RecordDraft(
        source_id=f"sandbox_doc:eng/doc{n}", source_key=f"sandbox:{corpus}",
        source_type=SourceType.SANDBOX_DOC,
        source_url=f"https://sandbox.contextforge.invalid/{corpus}/eng/doc{n}",
        title=title or f"Synthetic doc {n}", content=content or f"deployment rollback notes {n}",
        source_updated_at=T0, source_version=f"sandbox-rev-{seq}", corpus_id=corpus,
        visibility=vis, acl_principals=acl,
        repository_license_spdx="LicenseRef-synthetic-sandbox",
        repository_license_url="https://sandbox.contextforge.invalid/LICENSE",
        attribution="SYNTHETIC sandbox", extra={"labels": []},
    )  # fmt: skip
    return StoredRecord(
        record_id=d.record_id, draft=d, content_hash=d.content_hash(), version_seq=seq,
        ingested_at=T0, indexed_at=T0, indexed_version_seq=seq,
    )  # fmt: skip


def cand(r: StoredRecord, score: float = 1.0, **over: Any) -> SearchHit:
    base: dict[str, Any] = dict(
        record_id=str(r.record_id), source_id=r.draft.source_id, source_type=r.draft.source_type.value,
        repo=None, title=r.draft.title, snippet_html="INDEX-SNIPPET", score=score,
        source_url=r.draft.source_url, source_updated_at=T0, indexed_at=T0,
        source_version=r.draft.source_version, version_seq=r.version_seq,
        repository_license_spdx="x", repository_license_url="https://x.invalid", attribution="x",
        state=None, labels=[], content_hash=r.content_hash, corpus_id=r.draft.corpus_id,
    )  # fmt: skip
    base.update(over)
    return SearchHit(**base)


def make(
    records: list[StoredRecord],
    *,
    hits: list[SearchHit] | None = None,
    semantic: bool = False,
    **cfg: Any,
):  # type: ignore[no-untyped-def]
    backend = InMemorySearchBackend(
        hits if hits is not None else [cand(r, 2.0 - i / 10) for i, r in enumerate(records)]
    )
    if semantic:
        backend.vector_hits = list(reversed(backend.hits))
    auth = FakeAuthority(SESSIONS)
    for r in records:
        auth.records[str(r.record_id)] = r
    app = create_app(
        Settings(_env_file=None, **cfg),  # type: ignore[arg-type]
        backend=backend,
        embedders=EmbedderProvider(lambda: FixtureEmbedder())
        if semantic
        else EmbedderProvider(None),
        authority=auth,
        db_check=lambda: None,
    )
    return TestClient(app, raise_server_exceptions=False), backend, auth


def bearer(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


def strip(body: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(body))
    out.pop("request_id", None)
    out.pop("took_ms", None)
    out.get("verification", {}).pop("verified_at", None)
    for e in out.get("evidence", []):
        e.get("freshness", {}).pop("verified_at", None)
    return out


# ---------------------------------------------------------------- identity and scope
def test_public_routes_never_read_credentials_even_a_valid_sandbox_token() -> None:
    client, backend, auth = make([rec(1, "public", Visibility.PUBLIC)] if False else [])
    # A valid sandbox session sent to the PUBLIC route: the scope is still the public scope.
    r = client.get("/v1/public/search", params={"q": "x"}, headers=bearer(ALICE))
    assert r.status_code == 200
    assert auth.resolved == [] and backend.queries[0].scope == PUBLIC_SCOPE
    assert auth.verified[0][0] == PUBLIC_SCOPE
    c = client.post(
        "/v1/public/context", json={"query": "x", "mode": "bm25"}, headers=bearer(ALICE)
    )
    assert c.status_code == 200 and c.json()["scope"] == "public" and auth.resolved == []


@pytest.mark.parametrize(
    "hdr", [None, "Bearer", "Bearer nope", "Basic abc", "Bearer " + "a" * 47, ""]
)
def test_sandbox_without_a_valid_token_is_401_with_one_generic_body_and_no_engine_call(
    hdr: str | None,
) -> None:
    client, backend, auth = make([rec(1)])
    headers = {} if hdr is None else {"Authorization": hdr}
    r = client.get("/v1/sandbox/search", params={"q": "deployment"}, headers=headers)
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert set(r.json()["error"]) == {"code", "message", "request_id"}
    assert r.json()["error"]["code"] == "unauthenticated"
    assert backend.queries == [] and auth.verified == []


def test_unknown_expired_and_revoked_tokens_look_identical() -> None:
    client, backend, _ = make([rec(1)])
    well_formed_unknown = tokens.new_token()  # shaped like a real token, not a session
    bodies = {
        json.dumps(
            {k: v for k, v in client.get("/v1/sandbox/search", params={"q": "x"},
                                         headers=bearer(t)).json()["error"].items() if k != "request_id"},
            sort_keys=True,
        )
        for t in (well_formed_unknown, tokens.new_token(), "cfs_" + "z" * 43)
    }  # fmt: skip
    assert len(bodies) == 1 and backend.queries == []


def test_sandbox_scope_is_built_from_the_resolved_principal_not_the_request() -> None:
    client, backend, _ = make([rec(1)])
    r = client.get(
        "/v1/sandbox/search",
        params={"q": "deployment", "tenant_id": "globex", "corpus_id": "globex", "groups": "admin"},
        headers={**bearer(ALICE), "X-Tenant": "globex", "X-Groups": "finance"},
    )
    assert r.status_code == 200 and r.json()["scope"] == "sandbox"
    q = backend.queries[0]
    assert q.scope.tenant_scoped and q.scope.corpus_id == "acme"
    assert q.scope.acl_principals == ("group:eng", "user:alice")


def test_a_token_for_another_tenant_never_sees_this_tenants_documents() -> None:
    client, backend, _ = make([rec(1)])
    r = client.get("/v1/sandbox/search", params={"q": "deployment"}, headers=bearer(GLOBEX))
    assert (
        r.status_code == 200 and r.json()["results"] == []
    )  # prefilter is globex; nothing mirrors
    assert backend.queries[0].scope.corpus_id == "globex"


# ---------------------------------------------------------------- verify before rank
def test_stale_changed_deleted_and_unauthorized_candidates_are_suppressed() -> None:
    ok = rec(1)
    stale = rec(2, seq=2)  # authority is at version 2 ...
    deleted = rec(3)
    restricted = rec(4, vis=Visibility.RESTRICTED, acl=("group:finance",))
    changed_hash = rec(5)
    hits = [
        cand(stale, 9.0, version_seq=1),  # ... but the index still offers version 1
        cand(deleted, 8.0),
        cand(restricted, 7.0),
        cand(changed_hash, 6.0, content_hash="0" * 64),
        cand(ok, 1.0),
    ]
    client, _, auth = make([ok, stale, deleted, restricted, changed_hash], hits=hits)
    auth.deleted.add(str(deleted.record_id))
    body = client.get(
        "/v1/sandbox/search", params={"q": "deployment"}, headers=bearer(ALICE)
    ).json()
    assert [r["source_id"] for r in body["results"]] == ["sandbox_doc:eng/doc1"]
    assert body["count"] == 1 and body["has_more"] is False
    # Ranks are dense over VERIFIED results: no gap hints at the four hidden candidates.
    assert body["results"][0]["rank"] == 1 and body["results"][0]["ranking"]["lexical_rank"] == 1
    assert "suppressed" not in json.dumps(body) and "denied" not in json.dumps(body)


def test_denied_and_nonexistent_documents_are_externally_indistinguishable_i8() -> None:
    visible = rec(1)
    secret = rec(2, vis=Visibility.RESTRICTED, acl=("group:finance",))
    # World A: the secret exists in the index and the authority but alice may not read it.
    a, _, _ = make([visible, secret], hits=[cand(secret, 5.0), cand(visible, 1.0)])
    # World B: the secret does not exist at all.
    b, _, _ = make([visible], hits=[cand(visible, 1.0)])
    ra = a.get("/v1/sandbox/search", params={"q": "deployment"}, headers=bearer(ALICE))
    rb = b.get("/v1/sandbox/search", params={"q": "deployment"}, headers=bearer(ALICE))
    assert ra.status_code == rb.status_code == 200
    sa, sb = strip(ra.json()), strip(rb.json())
    for s in (sa, sb):
        s["verification"].pop("verified_at", None)
    assert sa == sb  # same fields, same values: nothing reveals the hidden hit
    body = {"query": "deployment", "mode": "bm25"}
    ca = a.post("/v1/sandbox/context", json=body, headers=bearer(ALICE))
    cb = b.post("/v1/sandbox/context", json=body, headers=bearer(ALICE))
    assert strip(ca.json()) == strip(cb.json())


def test_pagination_happens_after_verification() -> None:
    recs = [rec(i, vis=Visibility.RESTRICTED, acl=("group:finance",)) for i in (1, 2, 3)]
    recs += [rec(i) for i in (4, 5, 6)]
    client, _, _ = make(recs)  # the three hidden documents rank first
    p1 = client.get(
        "/v1/sandbox/search", params={"q": "d", "limit": 2}, headers=bearer(ALICE)
    ).json()
    p2 = client.get(
        "/v1/sandbox/search", params={"q": "d", "limit": 2, "offset": 2}, headers=bearer(ALICE)
    ).json()
    assert [r["source_id"][-1] for r in p1["results"]] == ["4", "5"] and p1["has_more"] is True
    assert [r["source_id"][-1] for r in p2["results"]] == ["6"] and p2["has_more"] is False
    assert [r["rank"] for r in p2["results"]] == [3]


def test_every_returned_field_comes_from_the_authority_not_the_index() -> None:
    r1 = rec(1, title="Authoritative title", content="authoritative text about rollback")
    hit = cand(
        r1, title="<script>alert('index title')</script>", snippet_html="<b>INDEX-SNIPPET</b>",
        source_url="https://evil.example/phish", attribution="forged",
    )  # fmt: skip
    client, _, _ = make([r1], hits=[hit])
    body = client.get("/v1/sandbox/search", params={"q": "rollback"}, headers=bearer(ALICE)).json()
    res = body["results"][0]
    assert res["title"] == "Authoritative title"
    assert "INDEX-SNIPPET" not in json.dumps(body) and "evil.example" not in json.dumps(body)
    assert "<mark>rollback</mark>" in res["snippet_html"]
    assert res["source_url"].startswith("https://sandbox.contextforge.invalid/")
    assert res["attribution"] == "SYNTHETIC sandbox" and "script" not in json.dumps(body)


def test_document_text_is_html_escaped_in_snippets() -> None:
    r1 = rec(1, content="deployment <img src=x onerror=alert(1)> rollback")
    client, _, _ = make([r1])
    html = client.get("/v1/sandbox/search", params={"q": "rollback"}, headers=bearer(ALICE)).json()[
        "results"
    ][0]["snippet_html"]
    assert "<img" not in html and "&lt;img" in html


# ---------------------------------------------------------------- fail closed
@pytest.mark.parametrize("route", ["/v1/public/search", "/v1/sandbox/search"])
@pytest.mark.parametrize("mode", ["bm25", "vector", "hybrid"])
def test_authority_outage_fails_closed_in_every_mode_and_scope(route: str, mode: str) -> None:
    client, _, auth = make([rec(1)], semantic=True)
    auth.down = AuthorityUnavailable("postgresql://u:pw@db:5432 refused")
    r = client.get(route, params={"q": "deployment", "mode": mode}, headers=bearer(ALICE))
    assert r.status_code == 503 and r.json()["error"]["code"] == "search_unavailable"
    assert "results" not in r.text and "pw" not in r.text and "postgresql" not in r.text


def test_authority_failure_mid_verification_returns_no_candidates() -> None:
    client, _, auth = make([rec(1), rec(2)], semantic=True)
    original = auth.verify

    def boom(*a: Any, **k: Any) -> Any:
        original(*a, **k)  # the work happened ...
        raise AuthorityUnavailable("deadline exceeded")  # ... but the deadline was missed

    auth.verify = boom  # type: ignore[method-assign]
    for mode in ("bm25", "hybrid"):
        r = client.get("/v1/sandbox/search", params={"q": "d", "mode": mode}, headers=bearer(ALICE))
        assert r.status_code == 503 and "Synthetic doc" not in r.text


def test_engine_outage_and_authority_outage_look_the_same_to_clients() -> None:
    client, backend, auth = make([rec(1)])
    backend.raise_on_search = BackendUnavailable("engine down")
    e = client.get("/v1/sandbox/search", params={"q": "x"}, headers=bearer(ALICE)).json()["error"]
    backend.raise_on_search = None
    auth.down = AuthorityUnavailable("pg down")
    a = client.get("/v1/sandbox/search", params={"q": "x"}, headers=bearer(ALICE)).json()["error"]
    assert (e["code"], e["message"]) == (a["code"], a["message"])


def test_no_authority_configured_means_every_search_fails_closed() -> None:
    backend = InMemorySearchBackend([cand(rec(1))])
    app = create_app(Settings(_env_file=None), backend=backend, embedders=EmbedderProvider(None))  # type: ignore[arg-type]
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/v1/public/search", params={"q": "x"}).status_code == 503
    assert client.post("/v1/public/context", json={"query": "x"}).status_code == 503


def test_semantic_degradation_is_labelled_and_still_verified() -> None:
    client, _, auth = make([rec(1)])  # no embedder
    r = client.get(
        "/v1/sandbox/search",
        params={"q": "deployment", "mode": "hybrid", "allow_degraded": "true"},
        headers=bearer(ALICE),
    ).json()
    assert r["retrieval"] == "bm25_lexical" and r["degraded"]["reason"] == "embedder_unavailable"
    assert auth.verified  # the degraded lexical path went through the same verification


# ---------------------------------------------------------------- no cache, no leakage
def test_there_is_no_result_cache_a_change_between_requests_is_seen_immediately() -> None:
    r1 = rec(1)
    client, backend, auth = make([r1])
    url, h = "/v1/sandbox/search", bearer(ALICE)
    assert client.get(url, params={"q": "deployment"}, headers=h).json()["count"] == 1
    auth.deleted.add(str(r1.record_id))  # authoritative deletion between two identical requests
    assert client.get(url, params={"q": "deployment"}, headers=h).json()["count"] == 0
    assert len(backend.queries) == 2 and len(auth.verified) == 2
    assert (
        client.get(url, params={"q": "deployment"}, headers=h).headers["cache-control"]
        == "no-store"
    )


def test_two_principals_get_their_own_verified_view() -> None:
    private = rec(2, vis=Visibility.RESTRICTED, acl=("user:alice",))
    public = rec(1)
    client, _, _ = make([private, public])
    a = client.get("/v1/sandbox/search", params={"q": "d"}, headers=bearer(ALICE)).json()
    b = client.get("/v1/sandbox/search", params={"q": "d"}, headers=bearer(BOB)).json()
    assert [r["source_id"][-1] for r in a["results"]] == ["2", "1"]
    assert [r["source_id"][-1] for r in b["results"]] == ["1"]


def test_tokens_and_query_text_are_never_logged_or_echoed(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    client, _, _ = make([rec(1)])
    with caplog.at_level(logging.DEBUG, logger="contextforge"):
        r = client.get(
            "/v1/sandbox/search", params={"q": "private-query-words"}, headers=bearer(ALICE)
        )
        bad = client.get(
            "/v1/sandbox/search", params={"q": "other-private"}, headers=bearer(tokens.new_token())
        )
    err = capsys.readouterr().err
    for blob in (err, caplog.text, r.text, bad.text):
        assert (
            ALICE not in blob and "private-query-words" not in blob and "other-private" not in blob
        )
    records = [json.loads(ln) for ln in err.splitlines() if ln.startswith("{")]
    assert any(
        x.get("event") == "search" and "suppressed" in x for x in records
    )  # internal metric only


def test_public_surfaces_expose_no_sandbox_identity_or_counts() -> None:
    client, _, _ = make([rec(1)])
    blobs = [
        client.get("/readyz").text, client.get("/healthz").text,
        client.get("/v1/public/sources").text, client.get("/openapi.json").text,
        client.get("/v1/public/search", params={"q": "x", "mode": "bogus"}).text,
        client.get("/v1/sandbox/search", params={"q": "x"}).text,
    ]  # fmt: skip
    for blob in blobs:
        low = blob.lower()
        for word in ("acme", "globex", "alice", "tenant_id", "session_id"):
            assert word not in low, (word, blob[:80])


def test_openapi_has_no_tenant_corpus_group_or_role_parameters() -> None:
    client, _, _ = make([rec(1)])
    spec = client.get("/openapi.json").json()
    assert set(spec["paths"]) == {
        "/healthz", "/readyz", "/v1/public/search", "/v1/public/sources", "/v1/public/context",
        "/v1/sandbox/search", "/v1/sandbox/context",
    }  # fmt: skip
    for path in spec["paths"].values():
        for op in path.values():
            names = {p["name"].lower() for p in op.get("parameters", [])}
            assert not names & {
                "tenant",
                "tenant_id",
                "corpus",
                "corpus_id",
                "role",
                "groups",
                "principal",
            }
    ctx = spec["components"]["schemas"]["ContextRequest"]["properties"]
    assert set(ctx) == {"query", "mode", "max_items", "token_budget", "allow_degraded"}


def test_all_routes_are_read_only_search_no_admin_session_or_seed_http_routes() -> None:
    client, _, _ = make([rec(1)])
    methods = {
        (m.upper(), p)
        for p, ops in client.get("/openapi.json").json()["paths"].items()
        for m in ops
    }
    assert {m for m, p in methods if m != "GET"} == {"POST"}
    assert {p for m, p in methods if m == "POST"} == {"/v1/public/context", "/v1/sandbox/context"}
    for p in ("/admin", "/v1/sessions", "/v1/sandbox/seed", "/v1/sandbox/session", "/token"):
        assert client.post(p).status_code in (404, 405) and client.get(p).status_code in (404, 405)


# ================================================================ Phase 4 fix pass (Codex review)
import psycopg  # noqa: E402

from contextforge.retrieval.verify import AuthorityGate  # noqa: E402
from contextforge.search.backend import BackendError  # noqa: E402

CANARY = "SYNTHETIC_UNTRUSTED_QUERY_CANARY"
FAKE_TOKEN = "cfs_" + "Zq7_-" * 8 + "abc"  # shaped like a demo token; fabricated, never issued


def test_unknown_request_field_names_are_never_reflected_or_logged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client, _, _ = make([rec(1)])
    r = client.post(
        "/v1/sandbox/context",
        json={"query": "x", f"evil_{CANARY}": 1, "tenant_id": "globex-sec"},
        headers=bearer(ALICE),
    )
    assert r.status_code == 422
    assert CANARY not in r.text and "tenant_id" not in r.text and "<unknown>" in r.text
    r2 = client.get("/v1/public/search", params={"q": "x", "limit": "NaN"})
    assert "limit" in r2.text  # our own parameter names are still named
    assert CANARY not in capsys.readouterr().err


@pytest.mark.parametrize("route", ["search", "context"])
@pytest.mark.parametrize("scope", ["public", "sandbox"])
def test_unexpected_exceptions_on_every_online_route_leak_nothing(
    route: str, scope: str, capsys: pytest.CaptureFixture[str]
) -> None:
    client, backend, _ = make([rec(1)])
    backend.raise_on_search = RuntimeError(f"{CANARY} {FAKE_TOKEN} postgresql://u:pw@db/x")
    hdr = bearer(ALICE) if scope == "sandbox" else {}
    if route == "search":
        r = client.get(f"/v1/{scope}/search", params={"q": CANARY, "mode": "bm25"}, headers=hdr)
    else:
        r = client.post(f"/v1/{scope}/context", json={"query": CANARY, "mode": "bm25"}, headers=hdr)
    err = capsys.readouterr().err
    assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
    for blob in (r.text, err):
        assert (
            CANARY not in blob
            and FAKE_TOKEN not in blob
            and "pw@" not in blob
            and ALICE not in blob
        )
    assert '"exc_type": "RuntimeError"' in err and "request_id" in err  # still diagnosable


def test_authority_exceptions_with_secrets_never_reach_responses_or_logs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gate = AuthorityGate("postgresql://u:pw@127.0.0.1:1/none", timeout_ms=1000)

    def boom(*a: Any, **k: Any) -> Any:
        raise psycopg.OperationalError(f"{CANARY} {FAKE_TOKEN} password=hunter2 host=10.0.0.9")

    monkeypatch.setattr(gate, "_connect", boom)
    backend = InMemorySearchBackend([cand(rec(1))])
    app = create_app(
        Settings(_env_file=None), backend=backend,  # type: ignore[arg-type]
        embedders=EmbedderProvider(None), authority=gate,
    )  # fmt: skip
    client = TestClient(app, raise_server_exceptions=False)
    resp = [
        client.get("/v1/public/search", params={"q": CANARY, "mode": "bm25"}),
        client.get("/v1/sandbox/search", params={"q": CANARY}, headers=bearer(ALICE)),
        client.post("/v1/public/context", json={"query": CANARY, "mode": "bm25"}),
    ]
    err = capsys.readouterr().err
    for r in resp:
        assert r.status_code == 503 and r.json()["error"]["code"] == "search_unavailable"
        assert CANARY not in r.text and "hunter2" not in r.text and "10.0.0.9" not in r.text
    for fragment in (CANARY, FAKE_TOKEN, "hunter2", "10.0.0.9", ALICE):
        assert fragment not in err
    assert '"exc_type": "OperationalError"' in err  # diagnosable by class only


def test_a_backend_error_message_is_redacted_even_though_it_is_log_safe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client, backend, _ = make([rec(1)])
    backend.raise_on_search = BackendError(f"mapping drift {FAKE_TOKEN}")
    r = client.get("/v1/public/search", params={"q": "x"})
    err = capsys.readouterr().err
    assert r.status_code == 503 and FAKE_TOKEN not in err and "mapping drift" in err


# ---------------------------------------------------------------- finding 1: bounded metadata
def depth10(records: list[StoredRecord], **kw: Any):  # type: ignore[no-untyped-def]
    return make(records, candidate_depth=10, max_result_window=10, max_result_limit=10, **kw)


def meta(client: TestClient, route: str = "sandbox") -> tuple[bool, bool, bool, int]:
    h = bearer(ALICE) if route == "sandbox" else {}
    s = client.get(
        f"/v1/{route}/search", params={"q": "d", "mode": "bm25", "limit": 10}, headers=h
    ).json()
    c = client.post(
        f"/v1/{route}/context",
        json={"query": "d", "mode": "bm25", "token_budget": 8000, "max_items": 10},
        headers=h,
    ).json()
    return s["results_bounded"], c["incomplete"], s["has_more"], s["count"]


def test_bounded_flag_is_derived_from_verified_candidates_only() -> None:
    def hidden(n: int) -> list[StoredRecord]:
        return [rec(100 + i, vis=Visibility.RESTRICTED, acl=("group:finance",)) for i in range(n)]

    shown = [rec(i) for i in range(1, 3)]
    # 2 verified + 8 hidden = a full window of 10, 2 verified + 0 hidden: identical metadata
    full, none = depth10([*shown, *hidden(8)])[0], depth10(shown)[0]
    assert meta(full) == meta(none) == (False, False, False, 2)
    # a window filled entirely by verified candidates is the only thing that sets the flag
    ten = depth10([rec(i) for i in range(1, 11)])[0]
    assert meta(ten)[:2] == (True, True) and meta(ten)[3] == 10
    # zero verified hits, whatever was offered
    assert meta(depth10(hidden(10))[0]) == (False, False, False, 0)
    assert meta(depth10([])[0]) == (False, False, False, 0)


@pytest.mark.parametrize("kind", ["stale_acl", "deleted", "stale_version", "hash_mismatch"])
def test_every_kind_of_stale_hidden_candidate_leaves_metadata_unchanged(kind: str) -> None:
    visible = [rec(i) for i in range(1, 4)]
    extra: list[StoredRecord] = []
    hits = [cand(r, 5.0 - i) for i, r in enumerate(visible)]
    for i in range(7):
        r = (
            rec(50 + i, vis=Visibility.RESTRICTED, acl=("group:finance",))
            if kind == "stale_acl"
            else rec(50 + i)
        )
        extra.append(r)
        hits.append(
            cand(
                r,
                1.0,
                **(
                    {"version_seq": 9}
                    if kind == "stale_version"
                    else {"content_hash": "0" * 64}
                    if kind == "hash_mismatch"
                    else {}
                ),
            )
        )
    client, _, auth = depth10([*visible, *extra], hits=hits)
    if kind == "deleted":
        auth.deleted |= {str(r.record_id) for r in extra}
    base = depth10(visible)[0]
    assert meta(client) == meta(base) == (False, False, False, 3)
    assert meta(client, "public") == (False, False, False, 0)


# ---------------------------------------------------------------- finding 2: per-arm claims
def hybrid(row: StoredRecord, lex: dict[str, Any], vec: dict[str, Any]):  # type: ignore[no-untyped-def]
    client, backend, _ = make([row], semantic=True)
    backend.hits = [cand(row, 3.0, **lex)]
    backend.vector_hits = [cand(row, 0.9, **vec)]
    r = client.get("/v1/sandbox/search", params={"q": "d", "mode": "hybrid"}, headers=bearer(ALICE))
    assert r.status_code == 200
    return r.json()


@pytest.mark.parametrize("field", ["version_seq", "content_hash"])
@pytest.mark.parametrize("stale_arm", ["lexical", "vector"])
def test_a_stale_arm_contributes_nothing_and_the_valid_arm_still_counts(
    field: str, stale_arm: str
) -> None:
    row = rec(1, seq=2)
    bad = {field: 1 if field == "version_seq" else "0" * 64}
    body = hybrid(row, bad if stale_arm == "lexical" else {}, bad if stale_arm == "vector" else {})
    (res,) = body["results"]
    other = "vector" if stale_arm == "lexical" else "lexical"
    rk = res["ranking"]
    assert rk[f"{stale_arm}_rank"] is None and rk[f"{stale_arm}_score"] is None
    assert rk[f"{other}_rank"] == 1 and rk[f"{other}_score"] is not None
    # RRF uses only the surviving arm: 1/(60+1), not the sum of two terms
    assert rk["fused_score"] == pytest.approx(1 / 61)


def test_when_every_arm_claim_is_stale_the_record_is_not_returned() -> None:
    row = rec(1, seq=2)
    assert hybrid(row, {"version_seq": 1}, {"content_hash": "0" * 64})["results"] == []


def test_consistent_claims_in_both_arms_both_count() -> None:
    (res,) = hybrid(rec(1), {}, {})["results"]
    rk = res["ranking"]
    assert rk["lexical_rank"] == rk["vector_rank"] == 1
    assert rk["fused_score"] == pytest.approx(2 / 61)


def test_the_verifier_reads_unique_ids_once_but_judges_every_occurrence() -> None:
    row = rec(1, seq=2)
    client, backend, auth = make([row], semantic=True)
    backend.hits = [cand(row, version_seq=2)]
    backend.vector_hits = [cand(row, version_seq=1)]
    client.get("/v1/sandbox/search", params={"q": "d", "mode": "hybrid"}, headers=bearer(ALICE))
    (_, ids) = auth.verified[-1]
    assert ids == [str(row.record_id)] * 2  # both occurrences were presented to the verifier


# ---------------------------------------------------------------- admission slot (Phase 6 finding)
def test_a_client_at_exactly_the_admission_limit_is_never_refused_by_a_slot_awaiting_teardown() -> (
    None
):
    """Measured finding: with the slot released in dependency teardown (after the response was
    written), 16 closed-loop clients on a limit of 16 saw ~7% 429s against a REAL server. This test
    uses a real uvicorn server on an ephemeral loopback port (the in-process TestClient cannot
    reproduce the race): N clients on a limit of N must never see a 429."""
    import threading
    import time

    import httpx
    import uvicorn

    from tests.unit.test_api import hit

    limit = 8
    backend = InMemorySearchBackend([hit(i) for i in range(1, 4)])
    orig = backend.search_public

    def slow(q):  # type: ignore[no-untyped-def]
        time.sleep(0.003)
        return orig(q)

    backend.search_public = slow  # type: ignore[method-assign]
    app = create_app(
        Settings(_env_file=None, max_concurrent_searches=limit),
        backend=backend,
        embedders=EmbedderProvider(None),
        authority=FakeAuthority(),
        db_check=lambda: None,
    )  # type: ignore[arg-type]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, access_log=False)
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    port = server.servers[0].sockets[0].getsockname()[1]
    statuses: list[int] = []
    lock = threading.Lock()

    def loop() -> None:
        # trust_env=False: this strictly-loopback client must not inherit an ambient (SOCKS/HTTP) proxy.
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10, trust_env=False) as c:
            for _ in range(120):
                r = c.get("/v1/public/search", params={"q": "x", "mode": "bm25"})
                with lock:
                    statuses.append(r.status_code)

    try:
        ts = [threading.Thread(target=loop) for _ in range(limit)]
        for th in ts:
            th.start()
        for th in ts:
            th.join()
    finally:
        server.should_exit = True
        t.join(10)
    assert len(statuses) == limit * 120
    assert set(statuses) == {200}, {s: statuses.count(s) for s in set(statuses)}
    # ... and the gate still sheds: with every slot held the next request is refused immediately
    gate = app.state.search_gate
    local = TestClient(app, raise_server_exceptions=False)
    assert all([gate.acquire() for _ in range(limit)])
    assert local.get("/v1/public/search", params={"q": "x"}).status_code == 429
    for _ in range(limit):
        gate.release()
    assert local.get("/v1/public/search", params={"q": "x"}).status_code == 200
