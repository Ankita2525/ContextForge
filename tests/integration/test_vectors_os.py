"""REAL OpenSearch k-NN, lexical and hybrid retrieval with controlled (scripted) vectors.

Vectors are unit axis vectors chosen by the test, so the geometry is exact and the expected
nearest neighbours are known in advance. No model weights are involved. Data is SYNTHETIC and
lives only in disposable ``cf-test-*`` indexes.
"""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient
from opensearchpy import OpenSearch

from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.retrieval.embeddings import EmbeddedText
from contextforge.retrieval.service import (
    EmbedderProvider,
    RetrievalRequest,
    RetrievalService,
    SemanticUnavailable,
)
from contextforge.search import opensearch_backend as osb
from contextforge.search.backend import (
    IndexOutcome,
    ModelMismatch,
    PublicVectorQuery,
    ScopeViolation,
    VectorPayload,
)
from contextforge.search.opensearch_backend import OpenSearchBackend
from tests.fakes import FIXTURE_MODEL_KEY, FixtureEmbedder
from tests.helpers import make_doc_stored, make_stored, persist

DIM = 384


def axis(i: int, mix: dict[int, float] | None = None) -> tuple[float, ...]:
    v = np.zeros(DIM, dtype=np.float32)
    v[i] = 1.0
    for j, w in (mix or {}).items():
        v[j] = w
    v /= np.linalg.norm(v)
    return tuple(float(x) for x in v)


def payload(vec: tuple[float, ...], key: str = FIXTURE_MODEL_KEY) -> VectorPayload:
    return VectorPayload(key, "f" * 64, vec)


class Scripted:
    """Test embedder that maps query text to a chosen vector (FIXTURE; never used in src/)."""

    model_key = FIXTURE_MODEL_KEY
    dim = DIM

    def __init__(self, mapping: dict[str, tuple[float, ...]]) -> None:
        self.mapping = mapping

    def embed_query(self, text: str) -> EmbeddedText:
        return EmbeddedText(np.array(self.mapping[text], dtype=np.float32), 3, False)

    def embed_passages(self, texts):  # type: ignore[no-untyped-def]
        raise AssertionError("not used")


def index(b: OpenSearchBackend, recs, vecs):  # type: ignore[no-untyped-def]
    res = b.index_records(
        recs, {r.record_id: payload(v) for r, v in zip(recs, vecs, strict=True) if v}
    )
    assert {r.outcome for r in res} == {IndexOutcome.INDEXED}
    b.refresh()


def vq(vec: tuple[float, ...], depth: int = 10, **kw: str) -> PublicVectorQuery:
    return PublicVectorQuery(vector=vec, model_key=FIXTURE_MODEL_KEY, depth=depth, **kw)  # type: ignore[arg-type]


def sids(page) -> list[int]:  # type: ignore[no-untyped-def]
    return [int(h.source_id.rsplit("#", 1)[1].lstrip("s")) for h in page.hits]


def test_knn_returns_real_nearest_neighbours_in_cosine_order(fx_backend: OpenSearchBackend) -> None:
    recs = [make_doc_stored(n, f"doc {n}", f"text {n}") for n in (1, 2, 3, 4)]
    vecs = [axis(1), axis(1, {2: 0.5}), axis(1, {3: 2.0}), axis(9)]  # cos to e1: 1.0, .89, .45, 0
    index(fx_backend, recs, vecs)
    page = fx_backend.search_public_vector(vq(axis(1), depth=3))
    assert sids(page) == [1, 2, 3]  # nearest first; the orthogonal doc is not among the 3 nearest
    scores = [h.score for h in page.hits]
    assert scores == sorted(scores, reverse=True) and scores[0] > scores[-1]
    assert page.total == 3 and page.total_relation == "candidates"
    full = fx_backend.search_public_vector(vq(axis(1), depth=10))
    assert sids(full)[:3] == [1, 2, 3] and len(full.hits) == 4  # k is a cap, not a pad


def test_filters_are_applied_inside_the_ann_search_so_k_is_not_wasted(
    fx_backend: OpenSearchBackend,
) -> None:
    """The 3 nearest documents are ineligible. A post-filter would return nothing for k=2."""
    near = axis(1)
    recs = [
        make_doc_stored(1, "tombstoned nearest", "x", tombstoned=True),
        make_doc_stored(
            2, "restricted twin nearest", "x", corpus_id="sandbox", visibility="restricted"
        ),
        make_doc_stored(3, "other corpus", "x", corpus_id="tenant-a", visibility="restricted"),
        make_doc_stored(4, "eligible far", "x"),
        make_doc_stored(5, "eligible farther", "x"),
    ]
    index(fx_backend, recs, [near, near, near, axis(1, {4: 1.0}), axis(1, {5: 3.0})])
    page = fx_backend.search_public_vector(vq(near, depth=2))
    assert sids(page) == [4, 5]  # two eligible documents returned although 3 ineligible are closer


def test_optional_filters_narrow_vector_results_exactly_like_lexical_ones(
    fx_backend: OpenSearchBackend,
) -> None:
    recs = [
        make_doc_stored(1, "needle a", "needle", repo="example/docs"),
        make_doc_stored(2, "needle b", "needle", repo="example/other"),
        make_stored(3, "needle c", "needle", state="closed"),
    ]
    index(fx_backend, recs, [axis(1), axis(1, {2: 0.1}), axis(1, {3: 0.1})])
    assert sids(fx_backend.search_public_vector(vq(axis(1), repo="example/other"))) == [2]
    assert [
        h.source_type
        for h in fx_backend.search_public_vector(vq(axis(1), source_type="github_issue")).hits
    ] == ["github_issue"]
    assert sids(fx_backend.search_public_vector(vq(axis(1), state="closed"))) == [3]
    both = fx_backend.search_public_vector(
        vq(axis(1), repo="example/docs", source_type="github_issue")
    )
    assert both.hits == []  # filters only ever narrow


def test_records_without_a_vector_are_invisible_to_vector_search_but_not_to_bm25(
    fx_backend: OpenSearchBackend,
) -> None:
    recs = [make_doc_stored(1, "with vector", "kiwi"), make_doc_stored(2, "no vector", "kiwi kiwi")]
    index(fx_backend, recs, [axis(1), None])
    assert sids(fx_backend.search_public_vector(vq(axis(1)))) == [1]
    lexical = fx_backend.search_public(
        __import__("contextforge.search.backend", fromlist=["x"]).PublicSearchQuery(
            text="kiwi", limit=10
        )
    )
    assert sorted(sids(lexical)) == [1, 2]
    assert fx_backend.vector_coverage() == (1, 2)  # coverage is reportable, not hidden


def test_raw_vectors_never_come_back_from_the_engine_or_into_hits(
    fx_backend: OpenSearchBackend, os_client: OpenSearch
) -> None:
    index(fx_backend, [make_doc_stored(1, "doc", "text")], [axis(1)])
    page = fx_backend.search_public_vector(vq(axis(1)))
    assert not any("embedding" in str(h.__dict__) for h in page.hits)
    raw = os_client.search(index=fx_backend.alias, body=osb.build_vector_query(vq(axis(1)), 1000))
    assert "embedding" not in raw["hits"]["hits"][0]["_source"]  # excluded server-side
    stored = os_client.get(index=fx_backend.index_name, id=page.hits[0].record_id)["_source"]
    assert len(stored["embedding"]) == DIM  # it IS stored (derived data), just never returned


def test_vector_search_fails_closed_if_the_engine_returns_out_of_scope_documents(
    fx_backend: OpenSearchBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    index(
        fx_backend,
        [
            make_doc_stored(1, "public", "x"),
            make_doc_stored(2, "restricted", "x", corpus_id="sandbox", visibility="restricted"),
        ],
        [axis(1, {2: 0.1}), axis(1)],
    )
    real = osb.scope_filters
    monkeypatch.setattr(osb, "scope_filters", lambda *a: [])  # simulate a broken/tampered query
    with pytest.raises(ScopeViolation) as exc:
        fx_backend.search_public_vector(vq(axis(1)))
    assert "restricted" not in str(exc.value)  # nothing from the offending document is surfaced
    monkeypatch.setattr(osb, "scope_filters", real)
    assert sids(fx_backend.search_public_vector(vq(axis(1)))) == [1]  # and the real query is clean


def test_an_index_built_for_another_model_refuses_vector_queries(
    os_client: OpenSearch, fx_backend: OpenSearchBackend
) -> None:
    index(fx_backend, [make_doc_stored(1, "doc", "text")], [axis(1)])
    stranger = OpenSearchBackend(os_client, fx_backend.alias, model_key="another-model@1+r1")
    with pytest.raises(ModelMismatch):
        stranger.search_public_vector(
            PublicVectorQuery(vector=axis(1), model_key="another-model@1+r1", depth=5)
        )
    with pytest.raises(ModelMismatch):  # and writing vectors of a foreign model is refused too
        fx_backend.index_records(
            [make_doc_stored(2, "d", "t")],
            {make_doc_stored(2, "d", "t").record_id: payload(axis(2), "another-model@1+r1")},
        )


def test_the_engine_itself_rejects_a_wrong_dimension_vector(
    os_client: OpenSearch, fx_backend: OpenSearchBackend
) -> None:
    rec = make_doc_stored(1, "doc", "text")
    from contextforge.search.mapping import to_document

    doc = to_document(rec, embedding=[0.1] * 10, embedding_model="m", embedding_fingerprint="f")
    doc["indexed_at"] = "2026-01-01T00:00:00Z"
    with pytest.raises(Exception, match=r"dimension|mapper_parsing"):
        os_client.index(index=fx_backend.index_name, id="x", body=doc)


# ------------------------------------------------------------------------------- hybrid / RRF
def hybrid_setup(b: OpenSearchBackend) -> RetrievalService:
    """V: vector-only match. L: lexical-only match. B: both, middling. Z: neither."""
    recs = [
        make_doc_stored(1, "vector favourite", "unrelated words only", parent="v.md"),
        make_doc_stored(2, "lexical favourite", "pineapple pineapple pineapple", parent="l.md"),
        make_doc_stored(3, "both middling", "pineapple appears once here", parent="b.md"),
        make_doc_stored(4, "neither", "nothing relevant at all", parent="z.md"),
    ]
    q = axis(10)
    index(b, recs, [axis(10, {1: 0.05}), axis(50), axis(10, {2: 1.5}), axis(80)])
    return RetrievalService(b, EmbedderProvider(lambda: Scripted({"pineapple": q})))


def test_hybrid_fuses_lexical_and_vector_arms_with_rrf_on_the_real_engine(
    fx_backend: OpenSearchBackend,
) -> None:
    svc = hybrid_setup(fx_backend)
    lex = svc.retrieve(RetrievalRequest(text="pineapple", mode="bm25", depth=10))
    vec = svc.retrieve(RetrievalRequest(text="pineapple", mode="vector", depth=10))
    hyb = svc.retrieve(RetrievalRequest(text="pineapple", mode="hybrid", depth=10, rrf_k=60))
    ident = lambda r: [h.hit.source_id.rsplit("#s", 1)[1] for h in r.hits]  # noqa: E731
    assert ident(lex)[:2] == ["2", "3"]  # BM25: the document repeating the term wins
    assert ident(vec)[:2] == ["1", "3"]  # k-NN: the geometric neighbour wins
    top = {h.hit.source_id.rsplit("#s", 1)[1]: h for h in hyb.hits}
    assert set(top) >= {"1", "2", "3"}  # each arm's favourite survives fusion
    assert top["3"].lexical_rank == 2 and top["3"].vector_rank == 2  # the document both like
    assert top["3"].fused_score == pytest.approx(2 / 62)
    assert top["1"].lexical_rank is None and top["1"].fused_score == pytest.approx(1 / 61)
    assert (
        top["2"].vector_rank is not None
    )  # k-NN returns up to `depth` candidates, not only close ones
    assert ident(hyb)[0] == "3"  # the consensus document ranks first: the point of fusion
    assert hyb.total_relation == "candidates" and hyb.total == len(hyb.hits)
    assert hyb.candidate_counts["vector"] == 4 and hyb.candidate_counts["lexical"] == 2


def test_document_unit_collapses_real_sections_of_one_page(fx_backend: OpenSearchBackend) -> None:
    recs = [
        make_doc_stored(1, "page a part 1", "pineapple", parent="a.md"),
        make_doc_stored(2, "page a part 2", "pineapple pineapple", parent="a.md"),
        make_doc_stored(3, "page b", "pineapple", parent="b.md"),
    ]
    index(fx_backend, recs, [axis(1), axis(1, {2: 0.1}), axis(1, {3: 1.0})])
    svc = RetrievalService(fx_backend, EmbedderProvider(lambda: Scripted({"pineapple": axis(1)})))
    for mode in ("bm25", "vector", "hybrid"):
        res = svc.retrieve(RetrievalRequest(text="pineapple", mode=mode, unit="document", depth=10))  # type: ignore[arg-type]
        parents = [r.hit.parent_id for r in res.hits]
        assert sorted(parents) == ["doc:example/docs:docs/a.md", "doc:example/docs:docs/b.md"], mode
        a = next(r for r in res.hits if r.hit.parent_id.endswith("a.md"))  # type: ignore[union-attr]
        assert a.sections_in_candidates == 2


def test_semantic_modes_refuse_a_v2_style_index_without_pretending(
    os_client: OpenSearch, fx_backend: OpenSearchBackend
) -> None:
    index(fx_backend, [make_doc_stored(1, "doc", "pineapple")], [axis(1)])
    no_model = OpenSearchBackend(os_client, fx_backend.alias)  # this process has no model key
    svc = RetrievalService(no_model, EmbedderProvider(lambda: Scripted({"pineapple": axis(1)})))
    with pytest.raises(SemanticUnavailable) as err:
        svc.retrieve(RetrievalRequest(text="pineapple", mode="hybrid"))
    assert err.value.code == "index_model_mismatch"
    degraded = svc.retrieve(RetrievalRequest(text="pineapple", mode="hybrid", allow_degraded=True))
    assert degraded.mode_served == "bm25" and degraded.degraded is not None
    assert [h.vector_rank for h in degraded.hits] == [None]


# ---------------------------------------------------------- the identifier gap, on the real engine
def test_identifier_aware_variant_finds_dotted_identifiers_the_baseline_misses(
    fx_backend: OpenSearchBackend,
) -> None:
    """Phase 1 observed that `opentelemetry` misses `opentelemetry.sdk.trace` (one token)."""
    recs = [
        make_doc_stored(
            1, "Tracing setup", "configure opentelemetry.sdk.trace and opentelemetry_sdk exporters"
        ),
        make_doc_stored(2, "Plain prose", "an opentelemetry integration guide"),
    ]
    index(fx_backend, recs, [axis(1), axis(2)])
    svc = RetrievalService(fx_backend, EmbedderProvider(None))
    base = svc.retrieve(RetrievalRequest(text="opentelemetry", mode="bm25"))
    ident = svc.retrieve(RetrievalRequest(text="opentelemetry", mode="bm25_ident"))
    assert [h.hit.source_id.rsplit("#s", 1)[1] for h in base.hits] == [
        "2"
    ]  # the baseline MISSES doc 1
    assert sorted(h.hit.source_id.rsplit("#s", 1)[1] for h in ident.hits) == ["1", "2"]
    camel = svc.retrieve(RetrievalRequest(text="response model", mode="bm25_ident"))
    assert camel.hits == []  # no spurious matches
    index(
        fx_backend,
        [make_doc_stored(3, "Params", "use response_model_exclude_unset here")],
        [axis(3)],
    )
    split = svc.retrieve(RetrievalRequest(text="exclude unset", mode="bm25_ident"))
    assert [h.hit.source_id.rsplit("#s", 1)[1] for h in split.hits] == ["3"]  # snake_case splits
    assert svc.retrieve(RetrievalRequest(text="exclude unset", mode="bm25")).hits == []  # baseline


# ------------------------------------------------------------------------- HTTP API, real engine
def test_http_api_serves_all_modes_from_the_real_index_and_ignores_forged_scope(
    fx_backend: OpenSearchBackend, os_url: str, pg_dsn: str, store
) -> None:  # type: ignore[no-untyped-def]
    recs = persist(
        store,
        [
            make_doc_stored(1, "public one", "pineapple", parent="a.md"),
            make_doc_stored(
                2, "restricted nearest", "pineapple", corpus_id="sandbox", visibility="restricted"
            ),
            make_doc_stored(3, "tombstoned nearest", "pineapple", tombstoned=True),
        ],
    )
    index(fx_backend, recs, [axis(1, {2: 0.3}), axis(1), axis(1)])
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url=pg_dsn,
        opensearch_url=os_url,
        opensearch_alias=fx_backend.alias,
    )
    provider = EmbedderProvider(lambda: Scripted({"pineapple": axis(1)}))
    client = TestClient(create_app(settings, backend=fx_backend, embedders=provider))
    for mode in ("bm25", "vector", "hybrid"):
        r = client.get(
            "/v1/public/search",
            params={
                "q": "pineapple",
                "mode": mode,
                "corpus_id": "sandbox",
                "visibility": "restricted",
            },
            headers={"X-Corpus-Id": "sandbox", "X-Tenant": "a"},
        )
        body = r.json()
        assert r.status_code == 200, (mode, body)
        assert [x["source_id"].rsplit("#s", 1)[1] for x in body["results"]] == ["1"], mode
        assert body["results"][0]["rights_status"] == "licensed_reviewed"
        assert body["results"][0]["parent_id"] == "doc:example/docs:docs/a.md"
        assert "embedding" not in r.text and "vector" not in body["results"][0]  # no raw vectors
    ready = client.get("/readyz").json()
    assert ready["status"] == "ready" and ready["capabilities"]["hybrid"]["ok"] is True
    # Coverage counts only the public active scope: the sandbox and tombstoned documents are not
    # counted (a count would reveal that they exist).
    detail = ready["capabilities"]["vector"]["detail"]
    assert detail.endswith("1 of 1 active documents have a vector") and FIXTURE_MODEL_KEY in detail


def test_http_api_reports_semantic_unavailability_and_labels_degradation(
    fx_backend: OpenSearchBackend, os_url: str, pg_dsn: str, store
) -> None:  # type: ignore[no-untyped-def]
    index(fx_backend, persist(store, [make_doc_stored(1, "public one", "pineapple")]), [axis(1)])
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url=pg_dsn,
        opensearch_url=os_url,
        opensearch_alias=fx_backend.alias,
    )
    client = TestClient(
        create_app(settings, backend=fx_backend, embedders=EmbedderProvider(None)),
        raise_server_exceptions=False,
    )
    r = client.get("/v1/public/search", params={"q": "pineapple", "mode": "hybrid"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "semantic_unavailable"
    ok = client.get(
        "/v1/public/search", params={"q": "pineapple", "mode": "hybrid", "allow_degraded": "true"}
    ).json()
    assert ok["retrieval"] == "bm25_lexical" and ok["degraded"]["reason"] == "embedder_unavailable"
    assert client.get("/readyz").json()["capabilities"]["vector"]["ok"] is False


_ = FixtureEmbedder
