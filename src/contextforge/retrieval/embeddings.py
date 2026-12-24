"""Local, pinned, CPU-only text embeddings (no network at inference time, no remote code).

One compact open model is used: BAAI/bge-small-en-v1.5 (MIT per its model card), run through
``onnxruntime`` from the repository's own ONNX export. ONNX is a data-only protobuf graph: loading
it executes no Python (``trust_remote_code`` has no equivalent here). Every model file is pinned to
a revision *and* a SHA-256 and re-verified every time the model is loaded.

Input recipe (part of the model key, so changing it can never silently reuse old vectors):

* passages: ``"{title}\\n\\n{content}"``, no prefix, truncated to 512 tokens
* queries:  ``"Represent this sentence for searching relevant passages: " + query``, <= 128 tokens
* pooling:  first ([CLS]) token of ``last_hidden_state``; then L2 normalisation, so cosine
  similarity equals the dot product

There is deliberately no fake/hash embedder in this package: a deterministic stand-in exists only
in ``tests/`` and can never be selected by configuration, the CLI, the API or the benchmark.
"""

from __future__ import annotations

import hashlib
import math
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np


class EmbeddingError(RuntimeError):
    """Embedding failed or produced an invalid vector (message is safe to log)."""


class ModelUnavailable(EmbeddingError):
    """The pinned model files are not present/verified locally. Semantic retrieval is off."""


@dataclass(frozen=True)
class ModelFile:
    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class ModelSpec:
    hf_repo: str
    revision: str  # full commit SHA of the Hugging Face repo
    short_name: str
    license_spdx: str
    license_evidence: str
    dim: int
    max_tokens: int
    query_max_tokens: int
    query_prefix: str
    pooling: str
    recipe_version: int
    files: tuple[ModelFile, ...]
    onnx_path: str
    tokenizer_path: str

    @property
    def key(self) -> str:
        """Identity of the vector space: model revision + input recipe. Stored with every vector."""
        return f"{self.short_name}@{self.revision[:12]}+r{self.recipe_version}"


BGE_SMALL_EN_V15 = ModelSpec(
    hf_repo="BAAI/bge-small-en-v1.5",
    revision="5c38ec7c405ec4b44b94cc5a9bb96e735b38267a",
    short_name="bge-small-en-v1.5",
    license_spdx="MIT",
    license_evidence=(
        "Model card README.md at the pinned revision declares 'license: mit' and, under "
        "'## License', 'FlagEmbedding is licensed under the MIT License ... The released models "
        "can be used for commercial purposes free of charge.'"
    ),
    dim=384,
    max_tokens=512,
    query_max_tokens=128,
    query_prefix="Represent this sentence for searching relevant passages: ",
    pooling="cls",
    recipe_version=1,
    onnx_path="onnx/model.onnx",
    tokenizer_path="tokenizer.json",
    files=(
        ModelFile(
            "onnx/model.onnx",
            "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
            133_093_490,
        ),
        ModelFile(
            "tokenizer.json",
            "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
            711_396,
        ),
        ModelFile(
            "config.json",
            "094f8e891b932f2000c92cfc663bac4c62069f5d8af5b5278c4306aef3084750",
            743,
        ),
        ModelFile(
            "1_Pooling/config.json",
            "d1caf60c96f5fba2157c0c26b76d80818fad6cf0b8eb5e73ec372ff9818eba5c",
            190,
        ),
        ModelFile(
            "README.md",
            "ddb964361a55c6e5dfca6361615854b260c9c960205d04c7520151aaa1d75837",
            94_783,
        ),
    ),
)


def model_path(model_dir: Path, spec: ModelSpec) -> Path:
    return model_dir / f"{spec.short_name}@{spec.revision[:12]}"


def passage_text(title: str, content: str) -> str:
    """The exact string embedded for a record (also what the fingerprint covers)."""
    return f"{title}\n\n{content}"


def input_fingerprint(model_key: str, text: str) -> str:
    """SHA-256 over model key + exact passage text: equal fingerprint <=> same vector expected."""
    return hashlib.sha256(f"{model_key}\n{text}".encode()).hexdigest()


def pack_vector(vec: np.ndarray) -> bytes:
    arr = np.asarray(vec, dtype="<f4")
    return arr.tobytes()


def unpack_vector(raw: bytes, dim: int) -> np.ndarray:
    if len(raw) != dim * 4:
        raise EmbeddingError("stored vector has the wrong size")
    return np.frombuffer(raw, dtype="<f4").astype(np.float32)


def validate_vector(vec: np.ndarray, dim: int) -> np.ndarray:
    """Reject wrong shape, NaN/inf, zero or non-unit vectors. Returns a float32 copy."""
    arr = np.asarray(vec, dtype=np.float32)
    if arr.shape != (dim,):
        raise EmbeddingError(f"vector has shape {arr.shape}, expected ({dim},)")
    if not np.all(np.isfinite(arr)):
        raise EmbeddingError("vector contains NaN or infinity")
    norm = float(np.linalg.norm(arr))
    if not math.isfinite(norm) or abs(norm - 1.0) > 1e-3:
        raise EmbeddingError(f"vector is not L2-normalised (norm {norm:.4f})")
    return arr.copy()


@dataclass(frozen=True)
class EmbeddedText:
    vector: np.ndarray
    token_count: int
    truncated: bool


class Embedder(Protocol):
    @property
    def model_key(self) -> str: ...
    @property
    def dim(self) -> int: ...
    def embed_passages(self, texts: Sequence[str]) -> list[EmbeddedText]: ...
    def embed_query(self, text: str) -> EmbeddedText: ...


def verify_model_files(spec: ModelSpec, directory: Path) -> None:
    """Raise ``ModelUnavailable`` unless every pinned file exists with the pinned SHA-256."""
    missing: list[str] = []
    for f in spec.files:
        p = directory / f.path
        if not p.is_file() or p.is_symlink() or p.stat().st_size != f.size:
            missing.append(f.path)
            continue
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        if h.hexdigest() != f.sha256:
            raise ModelUnavailable(f"model file {f.path} does not match its pinned SHA-256")
    if missing:
        raise ModelUnavailable(
            f"model files missing: {missing}; run `contextforge model fetch --download`"
        )


class OnnxEmbedder:
    """bge-small via onnxruntime on CPU. Thread-safe for concurrent ``run`` calls."""

    def __init__(self, spec: ModelSpec, model_dir: Path, *, threads: int = 4) -> None:
        directory = model_path(model_dir, spec)
        verify_model_files(spec, directory)
        import onnxruntime as ort  # imported lazily: the lexical-only path never needs it
        from tokenizers import Tokenizer

        self._spec = spec
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        so.log_severity_level = 3
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._session = ort.InferenceSession(
            str(directory / spec.onnx_path), sess_options=so, providers=["CPUExecutionProvider"]
        )
        names = {i.name for i in self._session.get_inputs()}
        if not {"input_ids", "attention_mask"} <= names:
            raise ModelUnavailable("unexpected ONNX model inputs")
        self._input_names = names
        self._tokenizer = Tokenizer.from_file(str(directory / spec.tokenizer_path))
        self._lock = threading.Lock()  # tokenizer truncation settings are mutable state

    @property
    def model_key(self) -> str:
        return self._spec.key

    @property
    def dim(self) -> int:
        return self._spec.dim

    def _encode(self, texts: Sequence[str], max_tokens: int) -> tuple[Any, list[bool], list[int]]:
        with self._lock:
            self._tokenizer.enable_truncation(max_length=max_tokens)
            self._tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")  # noqa: S106
            encs = self._tokenizer.encode_batch(list(texts))
        truncated = [bool(e.overflowing) for e in encs]
        counts = [int(sum(e.attention_mask)) for e in encs]
        return encs, truncated, counts

    def _run(self, texts: Sequence[str], max_tokens: int) -> list[EmbeddedText]:
        if not texts:
            return []
        encs, truncated, counts = self._encode(texts, max_tokens)
        ids = np.array([e.ids for e in encs], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
        feeds: dict[str, np.ndarray] = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.zeros_like(ids)
        try:
            hidden = self._session.run(["last_hidden_state"], feeds)[0]
        except Exception as exc:  # onnxruntime raises assorted types
            raise EmbeddingError(f"model inference failed ({type(exc).__name__})") from None
        if hidden.ndim != 3 or hidden.shape[0] != len(texts) or hidden.shape[2] != self._spec.dim:
            raise EmbeddingError("model output has an unexpected shape")
        pooled = hidden[:, 0, :].astype(np.float32)  # CLS pooling
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        if not np.all(np.isfinite(norms)) or np.any(norms == 0):
            raise EmbeddingError("model produced a degenerate vector")
        unit = pooled / norms
        return [
            EmbeddedText(validate_vector(unit[i], self._spec.dim), counts[i], truncated[i])
            for i in range(len(texts))
        ]

    def embed_passages(self, texts: Sequence[str]) -> list[EmbeddedText]:
        """Embed in input order. Sorted by length internally to keep padding small."""
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        out: list[EmbeddedText | None] = [None] * len(texts)
        chunk = 16
        for start in range(0, len(order), chunk):
            idx = order[start : start + chunk]
            for i, res in zip(
                idx, self._run([texts[i] for i in idx], self._spec.max_tokens), strict=True
            ):
                out[i] = res
        return [r for r in out if r is not None]

    def embed_query(self, text: str) -> EmbeddedText:
        if not text.strip():
            raise EmbeddingError("empty query")
        return self._run([self._spec.query_prefix + text], self._spec.query_max_tokens)[0]


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))
