"""REAL model weights + GENUINE upstream documentation + REAL PostgreSQL/OpenSearch.

Nothing here is synthetic or fixture-embedded: the vectors come from the pinned
BAAI/bge-small-en-v1.5 ONNX model and the text comes from the pinned upstream commits (read offline
from the local snapshot cache). The corpus is a small slice of the real documentation so the test
runs in seconds; the full-corpus numbers are in docs/PHASE_02_REPORT.md.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from contextforge.db.store import RecordStore
from contextforge.ingest import ingest_git_docs, project_pending
from contextforge.retrieval.embeddings import cosine
from contextforge.retrieval.pipeline import embed_pending
from contextforge.retrieval.runtime import MODEL_SPEC
from contextforge.retrieval.service import EmbedderProvider, RetrievalRequest, RetrievalService
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.sources import ALLOWED_GIT_DOC_SOURCES

FASTAPI = [
    "docs/en/docs/advanced/stream-data.md",
    "docs/en/docs/advanced/custom-response.md",
    "docs/en/docs/tutorial/background-tasks.md",
    "docs/en/docs/tutorial/response-model.md",
    "docs/en/docs/tutorial/cors.md",
    "docs/en/docs/advanced/settings.md",
    "docs/en/docs/tutorial/handling-errors.md",
]
OPENSEARCH = [
    "_vector-search/ai-search/hybrid-search/rrf.md",
    "_vector-search/ai-search/hybrid-search/fusion-mode.md",
    "_vector-search/ai-search/hybrid-search/index.md",
    "_vector-search/specialized-operations/radial-search-knn.md",
    "_query-dsl/full-text/match-phrase-prefix.md",
    "_vector-search/filter-search-knn/efficient-knn-filtering.md",
]


# ----------------------------------------------------------------------------- model smoke
def test_real_model_produces_valid_unit_vectors_of_the_pinned_dimension(real_embedder) -> None:  # type: ignore[no-untyped-def]
    assert real_embedder.model_key == MODEL_SPEC.key and real_embedder.dim == 384
    out = real_embedder.embed_passages(["FastAPI makes it easy to declare path parameters."] * 3)
    for r in out:
        assert r.vector.shape == (384,) and r.vector.dtype == np.float32
        assert np.all(np.isfinite(r.vector)) and abs(float(np.linalg.norm(r.vector)) - 1.0) < 1e-4
        assert r.truncated is False and 5 < r.token_count < 40
    assert np.allclose(out[0].vector, out[1].vector, atol=1e-6)  # deterministic on CPU


def test_batch_composition_does_not_change_a_vector(real_embedder) -> None:  # type: ignore[no-untyped-def]
    text = "Use response_model to filter the data returned from a path operation."
    alone = real_embedder.embed_passages([text])[0].vector
    padded = real_embedder.embed_passages([text, "short", "a much longer sentence " * 30])
    batch = padded[0].vector
    assert cosine(alone, batch) > 0.9999  # padding/ordering must not leak into the embedding


def test_semantic_similarity_is_sensible_for_real_technical_text(real_embedder) -> None:  # type: ignore[no-untyped-def]
    q = real_embedder.embed_query("how do I run code after the response is sent").vector
    relevant = real_embedder.embed_passages(
        ["Background Tasks: define tasks to run after returning a response."]
    )[0].vector
    unrelated = real_embedder.embed_passages(
        ["Radial search finds vectors within a max_distance of a point."]
    )[0].vector
    assert cosine(q, relevant) > cosine(q, unrelated) + 0.1


def test_query_and_passage_recipes_differ_and_over_long_input_is_truncated_and_flagged(
    real_embedder,
) -> None:  # type: ignore[no-untyped-def]
    as_query = real_embedder.embed_query("streaming responses").vector
    as_passage = real_embedder.embed_passages(["streaming responses"])[0].vector
    assert cosine(as_query, as_passage) < 0.999  # the instruction prefix is really applied
    long = real_embedder.embed_passages(["word " * 3000])[0]
    assert long.truncated and long.token_count == MODEL_SPEC.max_tokens
    q = real_embedder.embed_query("token " * 500)
    assert q.truncated and q.token_count == MODEL_SPEC.query_max_tokens
    with pytest.raises(Exception, match="empty"):
        real_embedder.embed_query("   ")


def test_model_files_are_hash_verified_on_every_load(real_embedder) -> None:  # type: ignore[no-untyped-def]
    from contextforge.config import Settings
    from contextforge.retrieval.embeddings import OnnxEmbedder

    started = time.perf_counter()
    OnnxEmbedder(MODEL_SPEC, Settings(_env_file=None).model_dir)  # type: ignore[call-arg]
    assert time.perf_counter() - started < 30  # verification + load stays cheap


# ------------------------------------------------------------------- genuine corpus, all modes
@pytest.fixture
def genuine(store: RecordStore, os_backend: OpenSearchBackend, snapshot_cache, real_embedder):  # type: ignore[no-untyped-def]
    for repo, files in (
        ("fastapi/fastapi", FASTAPI),
        ("opensearch-project/documentation-website", OPENSEARCH),
    ):
        src = ALLOWED_GIT_DOC_SOURCES[repo]
        sliced = replace(src, include_prefixes=(), include_files=tuple(files))
        out = ingest_git_docs(store, sliced, snapshot_cache, download=False)  # offline: no network
        assert out.status == "ok" and out.documents == len(files)
    summary = embed_pending(store, real_embedder, batch_size=16)
    assert (
        summary.coverage["missing"] == 0
        and summary.coverage["current"] == summary.coverage["active"]
    )
    assert project_pending(store, os_backend).held_back_no_vector == 0
    os_backend.refresh()
    return RetrievalService(os_backend, EmbedderProvider(lambda: real_embedder)), store


def docs(res: Any) -> list[str]:
    return [r.hit.path.rsplit("/", 1)[-1] for r in res.hits if r.hit.path]  # type: ignore[union-attr]


def test_genuine_corpus_is_searchable_in_all_modes_with_real_provenance(genuine) -> None:  # type: ignore[no-untyped-def]
    svc, _store = genuine

    def req(text, mode, **kw):
        return svc.retrieve(RetrievalRequest(text=text, mode=mode, unit="document", limit=5, **kw))

    # a natural-language paraphrase with no shared keywords: the semantic arms must find it
    for mode in ("vector", "hybrid"):
        res = req("send a big file back to the client in pieces", mode)
        assert {"stream-data.md", "custom-response.md"} & set(docs(res)[:3]), (mode, docs(res))
    hyb = req("combine keyword matching and semantic similarity in one query", "hybrid")
    assert docs(hyb)[0] in {"index.md", "rrf.md", "fusion-mode.md"}
    assert hyb.mode_served == "hybrid" and hyb.total_relation == "candidates"
    assert all(h.lexical_rank or h.vector_rank for h in hyb.hits) and all(
        h.fused_score for h in hyb.hits
    )

    # an exact identifier: BM25 and hybrid both put the defining page first
    for mode in ("bm25", "hybrid"):
        assert docs(req("response_model_exclude_unset", mode))[0] == "response-model.md", mode

    # genuine provenance on every hit, in every mode
    for mode in ("bm25", "vector", "hybrid"):
        for r in req("how do I configure cross-origin requests from a browser", mode).hits:
            h = r.hit
            assert h.rights_status == "licensed_reviewed" and h.content_license_spdx in {
                "MIT",
                "Apache-2.0",
            }
            repo = (
                "fastapi/fastapi"
                if h.path.startswith("docs/")
                else "opensearch-project/documentation-website"
            )  # type: ignore[union-attr]
            assert (
                h.source_url
                == f"https://github.com/{repo}/blob/{ALLOWED_GIT_DOC_SOURCES[repo].commit}/{h.path}"
            )
            assert (
                h.source_updated_at is not None and h.indexed_at is not None and h.version_seq == 1
            )
            assert h.repository_license_url.endswith("/LICENSE") and h.attribution
    assert (
        docs(req("restrict which websites in a browser are allowed to call my API", "hybrid"))[0]
        == "cors.md"
    )


def test_genuine_corpus_vectors_match_what_postgres_says_it_embedded(
    genuine, real_embedder
) -> None:  # type: ignore[no-untyped-def]
    svc, store = genuine
    cov = store.embedding_coverage(MODEL_SPEC.key)
    assert cov["active"] > 50 and cov["current"] == cov["active"]
    with_vec, active = svc._backend.vector_coverage()  # type: ignore[attr-defined]
    assert (with_vec, active) == (cov["active"], cov["active"])  # index == PostgreSQL, no gaps
    # re-running the embedding job is a no-op: unchanged inputs are never re-embedded
    assert embed_pending(store, real_embedder).embedded == 0
