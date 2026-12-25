"""Build a CANDIDATE publication bundle for the corrected Phase 8 site, without touching the approved one (local only).

    .venv/bin/python scripts/phase8_candidate_manifest.py [--dist web/showcase/dist] \
        [--approved data/local/publication/BUNDLE.json] [--out data/local/publication-phase8]

Unlike scripts/phase7_bundle.py this does NOT re-export from the authority or rebuild the data: the snapshot data
files must stay byte-identical to the approved bundle, so they are copied from the build output and compared with the
approved manifest. The script then runs the same hygiene scan as phase7_bundle.py over every file and writes
BUNDLE.json (same schema) listing every file with its SHA-256. It also prints which files changed against the approved
bundle. Nothing is published; the result needs owner approval and a rights/privacy review of the changed app files.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("phase7_bundle", ROOT / "scripts/phase7_bundle.py")
p7 = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
spec.loader.exec_module(p7)  # type: ignore[union-attr]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist", default=str(ROOT / "web/showcase/dist"))
    ap.add_argument("--approved", default=str(ROOT / "data/local/publication/BUNDLE.json"))
    ap.add_argument("--out", default=str(ROOT / "data/local/publication-phase8"))
    a = ap.parse_args()
    dist, out = Path(a.dist), Path(a.out)
    approved = json.loads(Path(a.approved).read_text())
    shutil.rmtree(out, ignore_errors=True)
    bundle = out / "bundle"
    shutil.copytree(dist, bundle)
    manifest = json.loads((bundle / "data/manifest.json").read_text())

    old = {f["path"]: f for f in approved["files"]}
    files = [
        {"path": p.relative_to(bundle).as_posix(), "bytes": p.stat().st_size, "sha256": p7.sha256(p)}
        for p in sorted(q for q in bundle.rglob("*") if q.is_file())
    ]
    new = {f["path"]: f for f in files}
    data_old = {k: v for k, v in old.items() if k.startswith("data/")}
    data_new = {k: v for k, v in new.items() if k.startswith("data/")}
    data_identical = data_old == data_new
    changed = sorted(k for k in new if k in old and new[k]["sha256"] != old[k]["sha256"] and not k.startswith("data/"))
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    problems = p7.scan(bundle, manifest)
    if manifest["fingerprint_sha256"] != approved["fingerprint_sha256"]:
        problems.append("snapshot fingerprint differs from the approved bundle")
    if not data_identical:
        problems.append("data files differ from the approved bundle")
    summary = {
        "bundle_schema": "contextforge.publication.bundle/1",
        "snapshot_version": manifest["version"],
        "fingerprint_sha256": manifest["fingerprint_sha256"],
        "built_at": manifest["built_at"],
        "counts": manifest["counts"],
        "export_files": approved["export_files"],
        "file_count": len(files),
        "total_bytes": sum(f["bytes"] for f in files),
        "hygiene_problems": problems,
        "files": files,
    }
    (out / "BUNDLE.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("files", "export_files")}, indent=1))
    print("data files byte-identical to approved bundle:", data_identical, f"({len(data_new)} files)")
    print("app files changed:", changed)
    print("added:", added, "removed:", removed)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
