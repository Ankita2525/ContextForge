"""Build and review the complete static-showcase publication bundle (local only; publishes nothing).

    .venv/bin/python scripts/phase7_bundle.py [--built-at 2026-12-24T00:00:00Z]

Steps (each failure stops the run): export the publishable sections from the authority
(`contextforge publication export`), generate the evidence summary from recorded artifacts, build
the versioned snapshot data, build the production site, independently re-verify the data artifact
(shipped index derived only from shipped text; hashes; schema; equality with the export), scan EVERY
distributable file for content that must not be public, and write ``BUNDLE.json`` listing every
file with its SHA-256. The bundle directory is exactly what a static host would serve.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
WORK = ROOT / "data/local/publication"
NODE = "/opt/homebrew/opt/node@22/bin"
ALLOWED_SUFFIXES = {".html", ".js", ".css", ".json", ".txt", ".svg"}
# ---- hygiene rules, by file class -------------------------------------------------------------
# Every exception is deliberate and explained; nothing here is a blanket allowance.
SECRETISH = [  # must appear NOWHERE in the bundle
    r"/Users/",
    r"CONTEXTFORGE_",
    r"@gmail\.",
    r"-----BEGIN",
    r"AKIA[0-9A-Z]{16}",
    r"gh[pousr]_[A-Za-z0-9]{20}",
    r"github_pat_",
    r"sourceMappingURL",
    r"qrels",
    r"acl_principals",
    r"github_issue",
    r"synthetic_sandbox",
    r"record_id",
]
# Soft words: forbidden in OUR application code, but they occur legitimately inside (a) vendored React
# (iframe `sandbox`, `localhost` in a dev-only message, input type `password`), (b) the shared Phase 5
# stylesheet (selectors for the local app's sandbox UI: class names only, no data) and (c) the quoted
# documentation text (FastAPI/OpenSearch pages discuss passwords, tenants, 127.0.0.1 ...).
SOFT = [r"sandbox", r"localhost", r"127\.0\.0\.1", r"password", r"tenant", r"bearer\s", r"/users/"]
APP_URL = re.compile(
    r"^(?:https://github\.com/(?:fastapi/fastapi|opensearch-project/documentation-website)(?:/blob/[0-9a-f]{40}/[A-Za-z0-9_./-]+)?"
    r"|http://www\.w3\.org/(?:1999/xlink|2000/svg|XML/1998/namespace|1998/Math/MathML)"  # XML namespace identifiers in React
    r"|https://react\.dev/errors/"
    # Phase 8: the header and footer link to the project's own public source repository (exact URL, nothing under it).
    r"|https://github\.com/Ankita2525/ContextForge(?![A-Za-z0-9_./-]))"
)


def owner_markers() -> list[str]:
    """The owner's own identifiers (git user e-mail and its local part), read at runtime so they are
    never written into the repository. Anything found in the bundle is a leak."""
    out = subprocess.run(["git", "config", "user.email"], capture_output=True, text=True, cwd=ROOT)
    email = out.stdout.strip()
    return [email, email.split("@")[0]] if "@" in email and len(email.split("@")[0]) >= 4 else []


def _strings(node: object) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, list):
        return [x for v in node for x in _strings(v)]
    if isinstance(node, dict):
        return [x for v in node.values() for x in _strings(v)] + list(node.keys())
    return []


def scan(dist: Path, manifest: dict) -> list[str]:  # type: ignore[type-arg]
    problems: list[str] = []
    data_names = {manifest["files"][k]["name"]: k for k in ("docs", "index", "notices", "evidence")}
    for f in sorted(p for p in dist.rglob("*") if p.is_file()):
        rel = f.relative_to(dist).as_posix()
        if f.suffix not in ALLOWED_SUFFIXES:
            problems.append(f"file type not allowed: {rel}")
            continue
        text = f.read_text(encoding="utf-8")
        kind = data_names.get(f.name)
        for pat in SECRETISH:
            if re.search(pat, text):
                problems.append(f"forbidden pattern /{pat}/ in {rel}")
        for marker in owner_markers():
            if marker.lower() in text.lower():
                problems.append(f"owner identifier in {rel}")
        if kind is None and f.suffix in {".html", ".js"}:  # our own code and markup
            for pat in SOFT:
                if re.search(pat, text, re.IGNORECASE) and not (
                    f.suffix == ".js" and f.parent.name == "assets"
                ):
                    problems.append(f"forbidden pattern /{pat}/ in {rel}")
            for u in set(re.findall(r"https?://[^\s\"'`<>)\\,]+", text)):
                if not APP_URL.match(u.rstrip(".,;")):
                    problems.append(f"unexpected URL {u[:80]} in {rel}")
        if kind in {"docs", "evidence", "index"}:
            strings = _strings(json.loads(text))
            for st in strings:
                for e in re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}", st):
                    if not e.lower().endswith(("@example.com", "@example.org")):
                        problems.append(f"e-mail address in {rel}")
            if kind == "docs":
                for sec in json.loads(text)["sections"]:
                    if not re.match(
                        r"^https://github\.com/(fastapi/fastapi|opensearch-project/documentation-website)/blob/[0-9a-f]{40}/",
                        sec["url"],
                    ):
                        problems.append(f"section URL outside the allowlist in {rel}")
    return problems


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess[str]:  # type: ignore[type-arg]
    env = {**os.environ, "PATH": f"{NODE}:{os.environ['PATH']}"}
    return subprocess.run(cmd, check=True, capture_output=True, text=True, env=env, **kw)


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--built-at")
    args = ap.parse_args()
    export = WORK / "export"
    bundle = WORK / "bundle"
    shutil.rmtree(export, ignore_errors=True)
    shutil.rmtree(bundle, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)

    run(
        [str(ROOT / ".venv/bin/contextforge"), "publication", "export", "--out", str(export)],
        cwd=ROOT,
    )
    run([str(ROOT / ".venv/bin/contextforge"), "publication", "verify", str(export)], cwd=ROOT)
    from contextforge.publication_evidence import build_evidence

    ev = ROOT / "data/local/phase7/evidence.json"
    ev.parent.mkdir(parents=True, exist_ok=True)
    fingerprint = json.loads((export / "records.json").read_text())["fingerprint_sha256"]

    def build_data() -> dict:  # type: ignore[type-arg]
        ev.write_text(json.dumps(build_evidence(ROOT), indent=1, sort_keys=True) + "\n")
        cmd = [
            "node",
            "showcase/scripts/build-data.mjs",
            "--records",
            str(export / "records.json"),
            "--notices",
            str(export / "NOTICES.txt"),
            "--evidence",
            str(ev),
            "--out",
            "showcase/public/data",
        ]
        if args.built_at:
            cmd += ["--built-at", args.built_at]
        return json.loads(run(cmd, cwd=WEB).stdout)

    # Stage 1 builds the data so the engine can be evaluated on EXACTLY this corpus; stage 2 refreshes
    # the evaluation (dev split only) and rebuilds with it; the evidence must then carry this corpus's
    # fingerprint, or the build stops (a stale evaluation can never be shipped).
    build_data()
    rankings = WORK.parent / "phase7/rankings-dev.jsonl"
    run(
        [
            "node",
            "showcase/scripts/rank-queries.mjs",
            "--data",
            "showcase/public/data",
            "--queries",
            str(ROOT / "eval/queries.jsonl"),
            "--split",
            "dev",
            "--out",
            str(rankings),
        ],
        cwd=WEB,
    )
    run(
        [
            str(ROOT / ".venv/bin/python"),
            str(ROOT / "scripts/phase7_eval_browser.py"),
            "--rankings",
            str(rankings),
            "--manifest",
            str(WEB / "showcase/public/data/manifest.json"),
            "--label",
            "browser-bm25-dev",
            "--out",
            str(ROOT / "ops/measurements/phase7/browser-bm25-dev.json"),
        ],
        cwd=ROOT,
    )
    built = build_data()
    if built["problems"]:
        print("data review failed:", built["problems"], file=sys.stderr)
        return 1
    shipped = json.loads(ev.read_text())["browser_engine"]["artifact_fingerprint_sha256"]
    if shipped != fingerprint:
        print("stale evaluation: the evidence does not describe this corpus", file=sys.stderr)
        return 1
    run(["npm", "run", "showcase:build"], cwd=WEB)
    dist = WEB / "showcase/dist"
    shutil.copytree(dist, bundle)
    manifest = json.loads((bundle / "data/manifest.json").read_text())
    problems = scan(bundle, manifest)
    files = [
        {"path": p.relative_to(bundle).as_posix(), "bytes": p.stat().st_size, "sha256": sha256(p)}
        for p in sorted(q for q in bundle.rglob("*") if q.is_file())
    ]
    summary = {
        "bundle_schema": "contextforge.publication.bundle/1",
        "snapshot_version": manifest["version"],
        "fingerprint_sha256": manifest["fingerprint_sha256"],
        "built_at": manifest["built_at"],
        "counts": manifest["counts"],
        "export_files": json.loads((export / "EXPORT.json").read_text())["files"],
        "file_count": len(files),
        "total_bytes": sum(f["bytes"] for f in files),
        "hygiene_problems": problems,
        "files": files,
    }
    (WORK / "BUNDLE.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "files"}, indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
