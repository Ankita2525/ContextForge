"""Wiring: settings -> the pinned embedder provider (weights load lazily, never download)."""

from __future__ import annotations

from contextforge.config import Settings
from contextforge.retrieval.embeddings import BGE_SMALL_EN_V15, OnnxEmbedder
from contextforge.retrieval.service import EmbedderProvider

MODEL_SPEC = BGE_SMALL_EN_V15


def embedder_provider(settings: Settings) -> EmbedderProvider:
    def factory() -> OnnxEmbedder:
        return OnnxEmbedder(MODEL_SPEC, settings.model_dir, threads=settings.embedding_threads)

    return EmbedderProvider(factory)
