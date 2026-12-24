"""The deploy verifier refuses anything that is not byte-for-byte the approved bundle."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "verify_bundle", ROOT / "deploy/static/verify_bundle.py"
)
assert spec and spec.loader
vb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vb)


def site(tmp: Path) -> tuple[Path, dict]:  # type: ignore[type-arg]
    (tmp / "data").mkdir(parents=True)
    files = {"index.html": b"<html></html>", "data/m.json": b"{}"}
    for rel, data in files.items():
        (tmp / rel).write_bytes(data)
    bundle = {
        "bundle_schema": "contextforge.publication.bundle/1",
        "file_count": len(files),
        "total_bytes": sum(len(d) for d in files.values()),
        "files": [
            {"path": r, "bytes": len(d), "sha256": hashlib.sha256(d).hexdigest()}
            for r, d in files.items()
        ],
        "hygiene_problems": [],
    }
    return tmp, bundle


def test_exact_match_passes(tmp_path: Path) -> None:
    s, b = site(tmp_path)
    assert vb.verify(s, b) == []


@pytest.mark.parametrize("change", ["modify", "extra", "missing", "resize", "hygiene"])
def test_any_deviation_is_refused(tmp_path: Path, change: str) -> None:
    s, b = site(tmp_path)
    if change == "modify":
        (s / "data/m.json").write_bytes(b"{ }")  # same length would be caught by the hash
        (s / "index.html").write_bytes(b"<html>x</html>")
    elif change == "extra":
        (s / "extra.js").write_text("x")
    elif change == "missing":
        (s / "index.html").unlink()
    elif change == "resize":
        b["files"][0]["bytes"] += 1
    else:
        b["hygiene_problems"] = ["x"]
    assert vb.verify(s, b)


def test_same_length_tamper_is_caught_by_the_hash(tmp_path: Path) -> None:
    s, b = site(tmp_path)
    (s / "index.html").write_bytes(b"<html></htmL>")
    assert any("hash mismatch" in p for p in vb.verify(s, b))


def test_the_real_bundle_manifest_matches_its_directory() -> None:
    manifest = ROOT / "data/local/publication/BUNDLE.json"
    bundle_dir = ROOT / "data/local/publication/bundle"
    if not manifest.exists():
        pytest.skip("bundle not built (run scripts/phase7_bundle.py)")
    assert vb.verify(bundle_dir, json.loads(manifest.read_text())) == []


def test_symlink_to_matching_bytes_is_refused(tmp_path: Path) -> None:
    s, b = site(tmp_path / "site")
    target = tmp_path / "external.html"
    target.write_bytes((s / "index.html").read_bytes())
    (s / "index.html").unlink()
    (s / "index.html").symlink_to(target)
    assert any("symbolic link" in p for p in vb.verify(s, b))


def test_duplicate_manifest_entry_is_refused(tmp_path: Path) -> None:
    s, b = site(tmp_path)
    b["files"].append(b["files"][0])
    b["file_count"] += 1
    b["total_bytes"] += b["files"][0]["bytes"]
    assert any("duplicate" in p for p in vb.verify(s, b))


def test_missing_hygiene_result_is_refused(tmp_path: Path) -> None:
    s, b = site(tmp_path)
    del b["hygiene_problems"]
    assert vb.verify(s, b)
