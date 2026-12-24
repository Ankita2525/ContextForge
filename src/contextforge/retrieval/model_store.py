"""Explicit, opt-in download of the pinned embedding model files, verified by SHA-256.

Nothing here runs unless the operator passes ``--download``. Only the files and sizes pinned in
the ``ModelSpec`` are fetched, from ``huggingface.co/<repo>/resolve/<commit>/<file>``, over HTTPS,
with no credentials. A file that does not hash to its pinned SHA-256 is deleted, never used.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import httpx

from contextforge.retrieval.embeddings import (
    EmbeddingError,
    ModelSpec,
    ModelUnavailable,
    model_path,
    verify_model_files,
)

log = logging.getLogger("contextforge.model")
HF_HOST = "https://huggingface.co"


def fetch_model(
    spec: ModelSpec,
    model_dir: Path,
    *,
    download: bool,
    transport: httpx.BaseTransport | None = None,
) -> Path:
    """Ensure every pinned file is present and verified; download missing ones if allowed."""
    target = model_path(model_dir, spec)
    try:
        verify_model_files(spec, target)
        return target
    except ModelUnavailable:
        if not download:
            raise
    with httpx.Client(follow_redirects=True, timeout=120, transport=transport) as client:
        for f in spec.files:
            dest = target / f.path
            if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == f.sha256:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".part")
            url = f"{HF_HOST}/{spec.hf_repo}/resolve/{spec.revision}/{f.path}"
            h = hashlib.sha256()
            size = 0
            with client.stream("GET", url) as resp:
                if resp.status_code != 200:
                    raise EmbeddingError(f"download of {f.path} failed (HTTP {resp.status_code})")
                with tmp.open("wb") as out:
                    for block in resp.iter_bytes(1 << 20):
                        size += len(block)
                        if size > f.size:  # never accept more than the pinned size
                            tmp.unlink(missing_ok=True)
                            raise EmbeddingError(f"{f.path} is larger than its pinned size")
                        h.update(block)
                        out.write(block)
            if size != f.size or h.hexdigest() != f.sha256:
                tmp.unlink(missing_ok=True)
                raise EmbeddingError(f"{f.path} does not match its pinned size/SHA-256; discarded")
            tmp.replace(dest)
            log.info("model file downloaded", extra={"file": f.path, "bytes": size})
    verify_model_files(spec, target)
    return target
