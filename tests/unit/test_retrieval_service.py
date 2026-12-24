"""RetrievalService orchestration against LABELLED unit-test fakes (tests/fakes.py)."""

from __future__ import annotations

from typing import Any

import pytest

from contextforge.retrieval.embeddings import EmbeddedText, EmbeddingError, ModelUnavailable
from contextforge.retrieval.service import (
    EmbedderProvider,
    RetrievalRequest,
    RetrievalService,
    SemanticUnavailable,
)
from contextforge.search.backend import ModelMismatch, VectorSearchUnavailable
from tests.fakes import FixtureEmbedder, InMemorySearchBackend
from tests.unit.test_api import doc_hit


def service(
    lexical: list[int], vector: list[int], *, parents: dict[int, str] | None = None
) -> tuple[RetrievalService, InMemorySearchBackend]:
    parents = parents or {i: f"p{i}" for i in range(1, 10)}
    backend = InMemorySearchBackend([doc_hit(i, parents[i]) for i in lexical])
    backend.vector_hits = [
        doc_hit(i, parents[i], score=0.9 - n / 100) for n, i in enumerate(vector)
    ]
    return RetrievalService(backend, EmbedderProvider(lambda: FixtureEmbedder())), backend


def ids(res: Any) -> list[int]:
    return [int(r.hit.source_id.rsplit("#s", 1)[1]) for r in res.hits]


def test_hybrid_order_is_the_rrf_of_the_two_candidate_lists() -> None:
    svc, _ = service(lexical=[1, 2, 3, 4], vector=[3, 5, 1])
    res = svc.retrieve(RetrievalRequest(text="q", mode="hybrid", limit=10))
    # lexical ranks: 1->1 2->2 3->3 4->4 ; vector ranks: 3->1 5->2 1->3
    expected = {1: 1 / 61 + 1 / 63, 2: 1 / 62, 3: 1 / 63 + 1 / 61, 4: 1 / 64, 5: 1 / 62}
    got = {r.hit.source_id: r.fused_score for r in res.hits}
    assert {int(k.rsplit("#s", 1)[1]): v for k, v in got.items()} == pytest.approx(expected)
    # 1 and 3 tie on score (and on best rank): record_id ascending decides. Same for 2 and 5.
    assert ids(res) == [1, 3, 2, 5, 4]
    assert res.total == 5 and res.total_relation == "candidates"
    assert res.candidate_counts == {"vector": 3, "lexical": 4}


def test_same_request_always_gives_the_same_ranking() -> None:
    svc, _ = service(lexical=[1, 2, 3, 4], vector=[4, 3, 2, 1])
    first = ids(svc.retrieve(RetrievalRequest(text="q", mode="hybrid")))
    assert all(
        ids(svc.retrieve(RetrievalRequest(text="q", mode="hybrid"))) == first for _ in range(5)
    )


def test_every_arm_receives_identical_filters_and_the_configured_depth() -> None:
    svc, backend = service(lexical=[1], vector=[1])
    svc.retrieve(
        RetrievalRequest(
            text="q",
            mode="hybrid",
            depth=37,
            repo="fastapi/fastapi",
            state="open",
            source_type="doc_section",
            rrf_k=10,
        )
    )
    lq, vq = backend.queries[0], backend.vector_queries[0]
    assert (lq.repo, lq.state, lq.source_type) == (vq.repo, vq.state, vq.source_type)
    assert (lq.repo, lq.state, lq.source_type) == ("fastapi/fastapi", "open", "doc_section")
    assert lq.limit == 37 and lq.offset == 0 and vq.depth == 37


def test_bm25_section_mode_keeps_native_paging_and_engine_total() -> None:
    svc, backend = service(lexical=[1, 2, 3, 4, 5], vector=[])
    res = svc.retrieve(RetrievalRequest(text="q", mode="bm25", limit=2, offset=2))
    assert ids(res) == [3, 4] and [r.rank for r in res.hits] == [3, 4]
    assert res.total == 5 and res.total_relation == "eq"
    assert (
        backend.queries[0].limit == 2 and backend.queries[0].offset == 2
    )  # unchanged Phase 1 path
    assert backend.queries[0].lexical_variant == "standard" and backend.vector_queries == []


def test_ident_variant_is_only_used_when_explicitly_requested() -> None:
    svc, backend = service(lexical=[1], vector=[])
    svc.retrieve(RetrievalRequest(text="q", mode="bm25"))
    svc.retrieve(RetrievalRequest(text="q", mode="bm25_ident"))
    assert [q.lexical_variant for q in backend.queries] == ["standard", "ident"]


def test_document_unit_aggregates_identically_for_every_mode() -> None:
    parents = {1: "a", 2: "a", 3: "b", 4: "a", 5: "c"}
    svc, _ = service(lexical=[1, 2, 3, 4, 5], vector=[3, 2, 5], parents=parents)
    for mode in ("bm25", "vector", "hybrid"):
        res = svc.retrieve(RetrievalRequest(text="q", mode=mode, unit="document", limit=10))  # type: ignore[arg-type]
        docs = [r.hit.parent_id for r in res.hits]
        assert len(docs) == len(set(docs))  # one result per document, never two sections of one doc
        assert res.unit == "document" and res.total_relation == "candidates"
    hybrid = svc.retrieve(RetrievalRequest(text="q", mode="hybrid", unit="document", limit=10))
    assert hybrid.total == 3 and {r.sections_in_candidates for r in hybrid.hits} <= {1, 2, 3}


def test_semantic_failures_are_explicit_with_distinct_codes() -> None:
    cases: list[tuple[Exception | None, str]] = [
        (ModelMismatch("x"), "index_model_mismatch"),
        (VectorSearchUnavailable("x"), "index_has_no_vectors"),
    ]
    for exc, code in cases:
        svc, backend = service(lexical=[1], vector=[1])
        backend.raise_on_vector = exc
        with pytest.raises(SemanticUnavailable) as err:
            svc.retrieve(RetrievalRequest(text="q", mode="vector"))
        assert err.value.code == code


def test_embedder_failures_map_to_codes_and_never_reach_the_backend() -> None:
    class Broken:
        model_key = "x"
        dim = 384

        def embed_query(self, text: str) -> EmbeddedText:
            raise EmbeddingError("boom")

        def embed_passages(self, texts: Any) -> list[EmbeddedText]:
            raise EmbeddingError("boom")

    backend = InMemorySearchBackend([doc_hit(1, "a")])
    svc = RetrievalService(backend, EmbedderProvider(lambda: Broken()))  # type: ignore[arg-type,return-value]
    with pytest.raises(SemanticUnavailable) as err:
        svc.retrieve(RetrievalRequest(text="q", mode="hybrid"))
    assert (
        err.value.code == "embedding_failed"
        and backend.queries == []
        and backend.vector_queries == []
    )

    svc2 = RetrievalService(backend, EmbedderProvider(None))
    with pytest.raises(SemanticUnavailable) as err2:
        svc2.retrieve(RetrievalRequest(text="q", mode="vector"))
    assert err2.value.code == "embedder_unavailable"


def test_degraded_results_are_labelled_and_come_from_the_lexical_path_only() -> None:
    backend = InMemorySearchBackend([doc_hit(1, "a"), doc_hit(2, "b")])
    svc = RetrievalService(backend, EmbedderProvider(None))
    res = svc.retrieve(RetrievalRequest(text="q", mode="vector", allow_degraded=True))
    assert res.mode_requested == "vector" and res.mode_served == "bm25"
    assert res.degraded is not None and res.degraded.reason == "embedder_unavailable"
    assert all(r.vector_rank is None and r.fused_score is None for r in res.hits)


def test_embedder_provider_loads_lazily_once_and_backs_off_after_a_failure() -> None:
    calls = {"n": 0}

    def flaky() -> FixtureEmbedder:
        calls["n"] += 1
        raise ModelUnavailable("missing weights")

    provider = EmbedderProvider(flaky, retry_after_s=3600)
    assert calls["n"] == 0  # nothing happens at construction
    for _ in range(3):
        with pytest.raises(ModelUnavailable):
            provider.get()
    assert calls["n"] == 1  # the failure is remembered: no hammering the filesystem

    ok = EmbedderProvider(lambda: FixtureEmbedder())
    assert ok.get() is ok.get() and ok.peek() is not None


def test_long_queries_are_flagged_when_the_model_truncates_them() -> None:
    class Truncating(FixtureEmbedder):
        def embed_query(self, text: str) -> EmbeddedText:
            r = super().embed_query(text)
            return EmbeddedText(r.vector, r.token_count, True)

    backend = InMemorySearchBackend([doc_hit(1, "a")])
    backend.vector_hits = [doc_hit(1, "a", score=0.9)]
    res = RetrievalService(backend, EmbedderProvider(lambda: Truncating())).retrieve(
        RetrievalRequest(text="q", mode="vector")
    )
    assert "query_truncated_to_model_limit" in res.notes
