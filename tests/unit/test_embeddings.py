"""Embedding spec/validation/download logic. No model weights are needed (or loaded) here."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import httpx
import numpy as np
import pytest

from contextforge.retrieval.embeddings import (
    BGE_SMALL_EN_V15,
    EmbeddingError,
    ModelFile,
    ModelUnavailable,
    input_fingerprint,
    model_path,
    pack_vector,
    passage_text,
    unpack_vector,
    validate_vector,
    verify_model_files,
)
from contextforge.retrieval.model_store import fetch_model
from tests.fakes import FixtureEmbedder

SPEC = BGE_SMALL_EN_V15


def unit(dim: int = 384, seed: int = 0) -> np.ndarray:
    v = np.random.default_rng(seed).normal(size=dim).astype(np.float32)
    return v / np.linalg.norm(v)


def test_pinned_model_identity_is_complete_and_checks_the_declared_license() -> None:
    assert SPEC.hf_repo == "BAAI/bge-small-en-v1.5" and len(SPEC.revision) == 40
    assert SPEC.license_spdx == "MIT" and "license: mit" in SPEC.license_evidence
    assert SPEC.dim == 384 and SPEC.max_tokens == 512 and SPEC.pooling == "cls"
    assert SPEC.key == "bge-small-en-v1.5@5c38ec7c405e+r1"
    assert all(len(f.sha256) == 64 and f.size > 0 for f in SPEC.files)
    assert {f.path for f in SPEC.files} >= {SPEC.onnx_path, SPEC.tokenizer_path, "README.md"}
    assert SPEC.query_prefix.startswith("Represent this sentence")  # the recipe is part of the key


def test_input_fingerprint_depends_on_model_recipe_and_exact_text() -> None:
    text = passage_text("Title", "Body")
    assert text == "Title\n\nBody"
    base = input_fingerprint(SPEC.key, text)
    assert base == input_fingerprint(SPEC.key, text) and len(base) == 64
    assert base != input_fingerprint(SPEC.key, text + " ")
    assert base != input_fingerprint(replace(SPEC, recipe_version=2).key, text)
    assert base != input_fingerprint("other-model@abc+r1", text)


def test_vector_roundtrip_and_validation() -> None:
    v = unit()
    assert np.allclose(unpack_vector(pack_vector(v), 384), v)
    assert len(pack_vector(v)) == 384 * 4
    assert validate_vector(v, 384).shape == (384,)
    with pytest.raises(EmbeddingError):
        unpack_vector(b"\x00" * 10, 384)


@pytest.mark.parametrize(
    "bad",
    [np.full(384, np.nan), np.full(384, np.inf), np.zeros(384), np.ones(384), np.ones(383) / 19.0],
)
def test_invalid_vectors_are_rejected(bad: np.ndarray) -> None:
    with pytest.raises(EmbeddingError):
        validate_vector(bad, 384)


def test_fixture_embedder_is_deterministic_unit_norm_and_marked_as_a_fixture() -> None:
    e = FixtureEmbedder()
    a, b = e.embed_passages(["alpha beta gamma", "alpha beta gamma"])
    assert np.array_equal(a.vector, b.vector)
    assert abs(float(np.linalg.norm(a.vector)) - 1.0) < 1e-5
    near = float(e.embed_query("alpha beta").vector @ a.vector)
    far = float(e.embed_query("unrelated words entirely").vector @ a.vector)
    assert near > far
    assert "FIXTURE" in e.model_key and e.model_key != SPEC.key  # cannot match a real index


def make_files(root: Path, spec: object, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def tiny_spec(files: dict[str, bytes]) -> object:
    return replace(
        SPEC,
        files=tuple(ModelFile(k, hashlib.sha256(v).hexdigest(), len(v)) for k, v in files.items()),
    )


FILES = {"onnx/model.onnx": b"weights", "tokenizer.json": b"tok", "README.md": b"card"}


def test_verify_accepts_exact_files_and_rejects_missing_or_tampered(tmp_path: Path) -> None:
    spec = tiny_spec(FILES)
    directory = model_path(tmp_path, spec)  # type: ignore[arg-type]
    with pytest.raises(ModelUnavailable, match="missing"):
        verify_model_files(spec, directory)  # type: ignore[arg-type]
    make_files(directory, spec, FILES)
    verify_model_files(spec, directory)  # type: ignore[arg-type]
    (directory / "tokenizer.json").write_bytes(b"TOK")  # same size, different content
    with pytest.raises(ModelUnavailable, match="SHA-256"):
        verify_model_files(spec, directory)  # type: ignore[arg-type]


def test_symlinked_model_files_are_refused(tmp_path: Path) -> None:
    spec = tiny_spec(FILES)
    directory = model_path(tmp_path, spec)  # type: ignore[arg-type]
    make_files(directory, spec, FILES)
    elsewhere = tmp_path / "elsewhere.bin"
    elsewhere.write_bytes(FILES["tokenizer.json"])
    (directory / "tokenizer.json").unlink()
    (directory / "tokenizer.json").symlink_to(elsewhere)
    with pytest.raises(ModelUnavailable):
        verify_model_files(spec, directory)  # type: ignore[arg-type]


def serve(files: dict[str, bytes], status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "huggingface.co" and request.url.scheme == "https"
        assert f"/resolve/{SPEC.revision}/" in request.url.path
        assert "authorization" not in request.headers  # never sends credentials
        rel = request.url.path.split(f"/resolve/{SPEC.revision}/", 1)[1]
        return httpx.Response(status, content=files.get(rel, b""))

    return httpx.MockTransport(handler)


def test_download_is_opt_in_and_verifies_every_file(tmp_path: Path) -> None:
    spec = replace(tiny_spec(FILES))
    with pytest.raises(ModelUnavailable):  # without the flag nothing is fetched
        fetch_model(spec, tmp_path, download=False)  # type: ignore[arg-type]
    target = fetch_model(spec, tmp_path, download=True, transport=serve(FILES))  # type: ignore[arg-type]
    assert (target / "tokenizer.json").read_bytes() == b"tok"
    fetch_model(spec, tmp_path, download=False)  # type: ignore[arg-type]  # now verified locally


def test_download_discards_a_file_that_does_not_match_its_pin(tmp_path: Path) -> None:
    spec = tiny_spec(FILES)
    bad = {**FILES, "tokenizer.json": b"TOK"}  # wrong content, same size
    with pytest.raises(EmbeddingError, match="pinned size/SHA-256"):
        fetch_model(spec, tmp_path, download=True, transport=serve(bad))  # type: ignore[arg-type]
    target = model_path(tmp_path, spec)  # type: ignore[arg-type]
    assert not (target / "tokenizer.json").exists()  # never kept, never usable
    assert not list(target.rglob("*.part"))


def test_download_aborts_when_a_response_exceeds_the_pinned_size(tmp_path: Path) -> None:
    spec = tiny_spec(FILES)
    huge = {**FILES, "onnx/model.onnx": b"w" * 10_000}
    with pytest.raises(EmbeddingError, match="larger than its pinned size"):
        fetch_model(spec, tmp_path, download=True, transport=serve(huge))  # type: ignore[arg-type]


def test_download_reports_http_errors_without_leaking_anything(tmp_path: Path) -> None:
    spec = tiny_spec(FILES)
    with pytest.raises(EmbeddingError, match="HTTP 503"):
        fetch_model(spec, tmp_path, download=True, transport=serve(FILES, status=503))  # type: ignore[arg-type]
