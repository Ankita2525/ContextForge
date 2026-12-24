"""API behavior with an explicitly injected UNIT-TEST FAKE backend (see tests/fakes.py)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.retrieval.service import EmbedderProvider
from contextforge.search.backend import (
    BackendError,
    BackendTimeout,
    BackendUnavailable,
    ModelMismatch,
    ScopeViolation,
    SearchHit,
)
from tests.fakes import FakeAuthority, FixtureEmbedder, InMemorySearchBackend


def hit(i: int = 1, **over: Any) -> SearchHit:
    base = dict(
        record_id=f"00000000-0000-0000-0000-{i:012d}",
        source_id=f"github_issue:fastapi/fastapi#{i}",
        source_type="github_issue",
        repo="fastapi/fastapi",
        title=f"[SYNTHETIC FIXTURE] title {i}",
        snippet_html="a <mark>match</mark>",
        score=2.5 - i / 10,
        source_url=f"https://github.com/fastapi/fastapi/issues/{i}",
        source_updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        indexed_at=datetime(2026, 1, 2, tzinfo=UTC),
        source_version="v",
        version_seq=1,
        repository_license_spdx="MIT",
        repository_license_url="https://example.test/LICENSE",
        attribution="[SYNTHETIC FIXTURE] excerpt of a user-contributed issue",
        state="open",
        labels=["bug"],
        content_hash=f"{i:064x}",
    )
    base.update(over)
    return SearchHit(**base)


def make_client(
    backend: InMemorySearchBackend | None = None,
    embedders: EmbedderProvider | None = None,
    authority: FakeAuthority | None = None,
    **cfg: Any,
):
    backend = backend or InMemorySearchBackend([hit(i) for i in range(1, 6)])
    settings = Settings(_env_file=None, **cfg)  # type: ignore[arg-type]
    # No real model is ever loaded by unit tests: default is "no embedder configured".
    app = create_app(
        settings,
        backend=backend,
        embedders=embedders or EmbedderProvider(None),
        authority=authority or FakeAuthority(),
    )
    return TestClient(app, raise_server_exceptions=False), backend, app


def with_fixture_embedder() -> EmbedderProvider:
    return EmbedderProvider(lambda: FixtureEmbedder())


def test_healthz_makes_no_dependency_calls() -> None:
    client, backend, _ = make_client()
    backend.healthy = False
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_readyz_requires_the_authority_database() -> None:
    # Phase 4: every result is verified against PostgreSQL, so "no database" is NOT ready.
    client, _, _ = make_client()
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["database"] == {
        "ok": False,
        "detail": "authority database not configured",
    }


def make_ready_client(**cfg: Any):
    backend = InMemorySearchBackend([hit(i) for i in range(1, 6)])
    app = create_app(
        Settings(_env_file=None, **cfg),  # type: ignore[arg-type]
        backend=backend,
        embedders=EmbedderProvider(None),
        authority=FakeAuthority(),
        db_check=lambda: None,
    )
    return TestClient(app, raise_server_exceptions=False), backend, app


def test_readyz_reflects_backend_health() -> None:
    client, backend, _ = make_ready_client()
    assert client.get("/readyz").status_code == 200
    backend.healthy = False
    r = client.get("/readyz")
    assert r.status_code == 503 and r.json()["status"] == "not_ready"
    assert r.json()["checks"]["search"]["ok"] is False


def test_readyz_checks_database_when_configured() -> None:
    backend = InMemorySearchBackend()

    def broken() -> None:
        raise RuntimeError("postgresql://u:pw@h/db is down")

    app = create_app(Settings(_env_file=None), backend=backend, db_check=broken)  # type: ignore[arg-type]
    r = TestClient(app).get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["database"] == {"ok": False, "detail": "database unreachable"}
    assert "pw" not in r.text


def test_search_returns_typed_scored_results_with_provenance() -> None:
    client, _, _ = make_client()
    r = client.get("/v1/public/search", params={"q": "match", "limit": 2})
    assert r.status_code == 200
    body = r.json()
    assert body["scope"] == "public" and body["retrieval"] == "bm25_lexical"
    assert body["schema_version"] == "search/2"
    assert body["verification"]["status"] == "verified" and body["verification"]["verified_at"]
    assert body["count"] == 2 and body["limit"] == 2 and len(body["results"]) == 2
    assert body["has_more"] is True  # three verified results remain beyond this page
    # search/1 fields that could reveal hidden candidates are gone, not zeroed.
    for gone in ("total", "total_relation", "candidate_counts", "candidate_depth", "index",
                 "authority_verification", "took_ms_engine"):  # fmt: skip
        assert gone not in body
    first = body["results"][0]
    assert first["rank"] == 1 and first["score"] > 0
    assert first["source_url"].startswith("https://github.com/")
    for key in (
        "source_updated_at",
        "indexed_at",
        "source_version",
        "version_seq",
        "repository_license_spdx",
        "repository_license_url",
        "attribution",
    ):
        assert key in first
    # Provenance wording: repository licence metadata is never presented as the issue's licence.
    assert "license" not in first and "license_spdx" not in first
    assert "repository" in body["content_notice"].lower()
    assert "not the rights in an individual issue" in body["content_notice"]
    assert "freely redistributable" in body["content_notice"]
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_rank_accounts_for_offset() -> None:
    client, _, _ = make_client()
    body = client.get("/v1/public/search", params={"q": "x", "limit": 2, "offset": 2}).json()
    assert [h["rank"] for h in body["results"]] == [3, 4]


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"q": ""},
        {"q": "   "},
        {"q": "x" * 257},
        {"q": "x" * 5000},
        {"q": "x", "limit": 0},
        {"q": "x", "limit": 51},
        {"q": "x", "offset": -1},
        {"q": "x", "limit": 50, "offset": 51},
        {"q": "x", "repo": "torvalds/linux"},
        {"q": "x", "repo": "../../etc/passwd"},
        {"q": "x", "state": "deleted"},
        {"q": "x", "source_type": "jira"},
    ],
)
def test_invalid_requests_get_422_with_generic_error_and_no_backend_call(params: dict) -> None:
    client, backend, _ = make_client()
    r = client.get("/v1/public/search", params=params)
    assert r.status_code == 422
    assert set(r.json()["error"]) == {"code", "message", "request_id"}
    assert backend.queries == []


def test_validation_errors_do_not_echo_input() -> None:
    client, _, _ = make_client()
    r = client.get("/v1/public/search", params={"q": "x", "limit": "SECRET-PROBE"})
    assert r.status_code == 422 and "SECRET-PROBE" not in r.text


def test_scope_cannot_be_widened_by_params_headers_or_body_i1() -> None:
    client, backend, _ = make_client()
    r = client.get(
        "/v1/public/search",
        params={"q": "x", "corpus_id": "tenant-a", "tenant": "t", "visibility": "restricted"},
        headers={
            "X-Corpus-Id": "tenant-a",
            "X-Tenant": "t",
            "X-Role": "admin",
            "Authorization": "Bearer x",
        },
    )
    assert r.status_code == 200
    q = backend.queries[0]
    # The scope is the constant public scope; no request input reached it.
    from contextforge.access.scope import PUBLIC_SCOPE

    assert q.scope == PUBLIC_SCOPE and q.scope.corpus_id == "public" and not q.scope.acl_principals
    assert q.lexical_variant == "standard"  # the experimental analyzer is never reachable here


def test_openapi_exposes_no_tenant_or_corpus_parameters() -> None:
    _, _, app = make_client()
    params = {p["name"] for p in app.openapi()["paths"]["/v1/public/search"]["get"]["parameters"]}
    assert params == {
        "q", "limit", "offset", "repo", "state", "source_type", "mode", "unit", "allow_degraded",
    }  # fmt: skip


def test_request_id_is_server_generated() -> None:
    client, _, _ = make_client()
    r = client.get("/healthz", headers={"X-Request-ID": "attacker-chosen"})
    assert r.headers["x-request-id"] != "attacker-chosen" and len(r.headers["x-request-id"]) == 32


def test_backend_failures_map_to_generic_errors_without_internal_detail() -> None:
    client, backend, _ = make_client()
    backend.raise_on_search = BackendUnavailable(
        "connect to 10.0.0.7:9200 refused password=hunter2"
    )
    r = client.get("/v1/public/search", params={"q": "x"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "search_unavailable"
    assert "10.0.0.7" not in r.text and "hunter2" not in r.text
    backend.raise_on_search = BackendTimeout("slow")
    assert client.get("/v1/public/search", params={"q": "x"}).status_code == 504
    backend.raise_on_search = BackendError("mapping drift: ...")
    assert client.get("/v1/public/search", params={"q": "x"}).status_code == 503


def test_unhandled_error_does_not_leak_a_traceback() -> None:
    client, backend, _ = make_client()
    backend.raise_on_search = RuntimeError("internal: /Users/someone/secret/path")
    r = client.get("/v1/public/search", params={"q": "x"})
    assert r.status_code == 500 and "/Users/" not in r.text and "Traceback" not in r.text


def test_concurrency_gate_fails_fast_with_429() -> None:
    client, backend, app = make_client(max_concurrent_searches=1)
    gate = app.state.search_gate
    assert gate.acquire()  # simulate one in-flight search
    try:
        r = client.get("/v1/public/search", params={"q": "x"})
        assert r.status_code == 429 and r.json()["error"]["code"] == "too_many_requests"
        assert backend.queries == []
    finally:
        gate.release()
    assert client.get("/v1/public/search", params={"q": "x"}).status_code == 200


def test_gate_is_released_after_backend_error() -> None:
    client, backend, _ = make_client(max_concurrent_searches=1)
    backend.raise_on_search = BackendError("x")
    for _ in range(3):
        assert client.get("/v1/public/search", params={"q": "x"}).status_code == 503


def test_query_text_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    client, _, _ = make_client()
    with caplog.at_level(logging.DEBUG, logger="contextforge"):
        client.get("/v1/public/search", params={"q": "super-secret-probe-term"})
    assert "super-secret-probe-term" not in caplog.text


def test_sources_endpoint_fails_closed_without_database() -> None:
    client, _, _ = make_client()
    r = client.get("/v1/public/sources")
    assert r.status_code == 503 and "request_id" in r.json()["error"]


def test_query_control_characters_are_stripped_before_search() -> None:
    client, backend, _ = make_client()
    client.get("/v1/public/search", params={"q": "hello\x00 wor‮ld"})
    assert backend.queries[0].text == "hello world"


# ----------------------------------------------------------------------- Phase 2: modes
def doc_hit(i: int, parent: str, **over: Any) -> SearchHit:
    base: dict[str, Any] = dict(
        source_id=f"doc_section:fastapi/fastapi:docs/en/docs/{parent}.md#s{i}",
        source_type="doc_section",
        source_url=f"https://github.com/fastapi/fastapi/blob/{'a' * 40}/docs/en/docs/{parent}.md",
        parent_id=f"doc:fastapi/fastapi:docs/en/docs/{parent}.md",
        path=f"docs/en/docs/{parent}.md",
        anchor=f"s{i}",
        rights_status="licensed_reviewed",
        content_license_spdx="MIT",
        attribution="[SYNTHETIC FIXTURE] doc excerpt",
        state=None,
        labels=[],
    )
    base.update(over)
    return hit(i, **base)


def semantic_client(db: bool = False, **cfg: Any):
    backend = InMemorySearchBackend([doc_hit(i, f"p{i}") for i in range(1, 6)])
    backend.vector_hits = [doc_hit(i, f"p{i}", score=0.9 - i / 100) for i in (3, 1, 4)]
    client, _, app = make_client(backend, embedders=with_fixture_embedder(), **cfg)
    if db:
        app = create_app(
            Settings(_env_file=None, **cfg),  # type: ignore[arg-type]
            backend=backend,
            embedders=with_fixture_embedder(),
            authority=FakeAuthority(),
            db_check=lambda: None,
        )
        client = TestClient(app, raise_server_exceptions=False)
    return client, backend, app, backend


def test_default_mode_is_the_unchanged_phase1_bm25_path() -> None:
    client, backend, _ = make_client()
    body = client.get("/v1/public/search", params={"q": "x"}).json()
    assert body["retrieval"] == "bm25_lexical" and body["mode_requested"] == "bm25"
    assert body["degraded"] is None
    assert backend.vector_queries == []  # never touched the semantic path
    assert body["results"][0]["ranking"]["lexical_rank"] == 1
    assert body["results"][0]["ranking"]["vector_rank"] is None


def test_vector_mode_reports_no_candidate_counts_and_labels_itself() -> None:
    client, backend, _, _ = semantic_client()
    body = client.get("/v1/public/search", params={"q": "stream", "mode": "vector"}).json()
    assert body["retrieval"] == "vector_knn" and body["count"] == 3
    assert "total" not in body and "candidate_counts" not in body
    assert [r["ranking"]["vector_rank"] for r in body["results"]] == [1, 2, 3]
    assert backend.queries == []  # no lexical call in pure vector mode
    q = backend.vector_queries[0]
    assert q.model_key == FixtureEmbedder.model_key and q.depth == 100 and len(q.vector) == 384


def test_hybrid_mode_fuses_with_rrf_and_exposes_both_ranks_and_the_fused_score() -> None:
    client, backend, _, _ = semantic_client()
    body = client.get("/v1/public/search", params={"q": "stream", "mode": "hybrid"}).json()
    assert body["retrieval"] == "hybrid_rrf" and body["rrf_k"] == 60
    by_id = {r["parent_id"]: r for r in body["results"]}
    d1 = by_id["doc:fastapi/fastapi:docs/en/docs/p1.md"]  # lexical rank 1, vector rank 2
    assert d1["ranking"]["lexical_rank"] == 1 and d1["ranking"]["vector_rank"] == 2
    assert d1["ranking"]["fused_score"] == pytest.approx(1 / 61 + 1 / 62)
    assert d1["score"] == d1["ranking"]["fused_score"]  # hybrid score IS the fused score
    only_lex = by_id["doc:fastapi/fastapi:docs/en/docs/p2.md"]
    assert only_lex["ranking"]["vector_rank"] is None
    assert only_lex["ranking"]["fused_score"] == pytest.approx(1 / 62)
    assert "timings_ms" not in body  # per-stage engine timings are not a public contract
    # identical final filters in both arms
    assert (backend.queries[0].repo, backend.queries[0].state, backend.queries[0].source_type) == (
        backend.vector_queries[0].repo, backend.vector_queries[0].state,
        backend.vector_queries[0].source_type,
    )  # fmt: skip


def test_semantic_unavailable_is_an_explicit_503_never_silent_lexical() -> None:
    client, backend, _ = make_client()  # no embedder configured
    for mode in ("vector", "hybrid"):
        r = client.get("/v1/public/search", params={"q": "x", "mode": mode})
        assert r.status_code == 503 and r.json()["error"]["code"] == "semantic_unavailable"
        assert "embedder_unavailable" in r.json()["error"]["message"]
    assert backend.queries == [] and backend.vector_queries == []


def test_allow_degraded_serves_labelled_lexical_not_semantic() -> None:
    client, _backend, _ = make_client()
    r = client.get("/v1/public/search", params={"q": "x", "mode": "hybrid", "allow_degraded": True})
    body = r.json()
    assert r.status_code == 200
    assert body["retrieval"] == "bm25_lexical"  # NEVER labelled hybrid/vector
    assert body["mode_requested"] == "hybrid"
    assert body["degraded"] == {
        "requested": "hybrid",
        "served": "bm25",
        "reason": "embedder_unavailable",
    }
    assert body["rrf_k"] is None


def test_index_model_mismatch_and_missing_vector_field_are_refused() -> None:
    client, backend, _, _ = semantic_client()
    backend.raise_on_vector = ModelMismatch("index built for another model")
    r = client.get("/v1/public/search", params={"q": "x", "mode": "vector"})
    assert r.status_code == 503 and "index_model_mismatch" in r.json()["error"]["message"]


def test_scope_violation_in_any_arm_fails_the_whole_response() -> None:
    client, backend, _, _ = semantic_client()
    backend.raise_on_vector = ScopeViolation("out of scope")
    for mode in ("vector", "hybrid"):
        r = client.get("/v1/public/search", params={"q": "x", "mode": mode})
        assert r.status_code == 503 and "results" not in r.text  # no partial page, no total
        assert r.json()["error"]["code"] == "search_unavailable"


def test_document_unit_collapses_sections_to_their_best_ranked_section() -> None:
    backend = InMemorySearchBackend(
        [
            doc_hit(1, "a"),
            doc_hit(2, "a", anchor="s2"),
            doc_hit(3, "b"),
            doc_hit(4, "a", anchor="s4"),
        ]
    )
    client, _, _ = make_client(backend)
    body = client.get("/v1/public/search", params={"q": "x", "unit": "document"}).json()
    assert body["unit"] == "document"
    assert [r["parent_id"].rsplit("/", 1)[1] for r in body["results"]] == ["a.md", "b.md"]
    assert body["results"][0]["sections_in_candidates"] == 3
    assert body["count"] == 2 and body["has_more"] is False


def test_forged_scope_input_is_ignored_in_every_mode() -> None:
    client, backend, _, _ = semantic_client()
    for mode in ("bm25", "vector", "hybrid"):
        r = client.get(
            "/v1/public/search",
            params={"q": "x", "mode": mode, "corpus_id": "tenant-a", "visibility": "restricted"},
            headers={"X-Corpus-Id": "tenant-a", "X-Tenant": "t", "Authorization": "Bearer x"},
        )
        assert r.status_code == 200
    from contextforge.access.scope import PUBLIC_SCOPE

    assert backend.vector_queries and all(vq.scope == PUBLIC_SCOPE for vq in backend.vector_queries)
    assert all(q.scope == PUBLIC_SCOPE for q in backend.queries)


def test_window_is_bounded_for_semantic_modes_too() -> None:
    client, _, _, _ = semantic_client()
    assert (
        client.get(
            "/v1/public/search", params={"q": "x", "mode": "hybrid", "offset": 95, "limit": 10}
        ).status_code
        == 422
    )
    assert client.get("/v1/public/search", params={"q": "x", "mode": "nonsense"}).status_code == 422


def test_readyz_reports_capabilities_separately_from_readiness() -> None:
    client, _backend, _ = make_ready_client()  # no embedder: lexical ready, semantic not
    body = client.get("/readyz").json()
    assert body["status"] == "ready"
    assert body["capabilities"]["bm25"]["ok"] is True
    assert body["capabilities"]["vector"]["ok"] is False
    assert body["capabilities"]["hybrid"]["ok"] is False
    client2, _, _, _ = semantic_client(db=True)
    assert client2.get("/readyz").json()["capabilities"]["hybrid"]["ok"] is True


def test_logs_never_contain_query_text_or_vectors(capsys: pytest.CaptureFixture[str]) -> None:
    import json

    client, _, _, _ = semantic_client()
    client.get("/v1/public/search", params={"q": "secret-query-words", "mode": "hybrid"})
    err = capsys.readouterr().err
    records = [json.loads(line) for line in err.splitlines() if line.startswith("{")]
    assert any(r["event"] == "search" and r["mode"] == "hybrid" for r in records)
    assert "secret-query-words" not in err  # the app's JSON logs carry the query length only
    assert not any(
        isinstance(v, list) and len(v) >= 100 for r in records for v in r.values()
    )  # no raw vector (or any large payload) in a log record


# ----------------------------------------------------------------------- Phase 3: no ops leakage
def test_public_surfaces_expose_nothing_about_the_queue_workers_or_internal_counts() -> None:
    client, _, _, _ = semantic_client()
    blobs = [
        client.get("/readyz").text,
        client.get("/healthz").text,
        client.get("/v1/public/search", params={"q": "x", "mode": "hybrid"}).text,
        client.get("/v1/public/search", params={"q": "x", "mode": "nonsense"}).text,
        client.get("/openapi.json").text,
    ]
    forbidden = ("outbox", "lease", "dead_letter", "dead letter", "attempts", "backlog", "reconcile",
                 "worker", "fencing", "next_attempt")  # fmt: skip
    for blob in blobs:
        low = blob.lower()
        assert not [w for w in forbidden if w in low], (
            blob[:120],
            [w for w in forbidden if w in low],
        )
    paths = set(client.get("/openapi.json").json()["paths"])
    assert paths == {
        "/healthz",
        "/readyz",
        "/v1/public/search",
        "/v1/public/sources",
        "/v1/public/context",
        "/v1/sandbox/search",
        "/v1/sandbox/context",
    }  # no ops route and no admin/session/seed route
