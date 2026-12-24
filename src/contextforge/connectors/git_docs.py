"""Bounded documentation connector over a *pinned* public Git commit (read-only git only).

Safety properties (each is covered by a unit test):

* Network access only when the caller passes ``download=True`` (CLI ``--download``). Reading an
  already-fetched snapshot runs with ``GIT_NO_LAZY_FETCH=1`` so it can never reach the network.
* Only ``https://github.com/<allowlisted repo>.git`` is ever fetched, at a full 40-hex commit
  from the allowlist, never a branch name. ``fetch.fsckObjects`` is on, and every blob is
  re-hashed locally against the tree entry before use.
* git runs without a shell, without the user's global/system config, without hooks and with
  ``core.symlinks=false``. Nothing from the repository is ever executed or imported: files are
  read as bytes through ``git cat-file`` and treated as untrusted text.
* Paths must match a strict pattern, be regular non-executable files (mode 100644) ending in
  ``.md`` and sit under an allowlisted prefix; symlinks, submodules, executables and anything
  outside the allowlist are skipped and counted.
* The reviewed LICENSE (and NOTICE) blob SHA must equal the one at the pinned commit, or the
  run is refused.
* Hard caps: file count, blob size, tree size, git output size and wall-clock timeouts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from contextforge.connectors.doc_markdown import CHUNKER_VERSION, ChunkLimits, extract_sections
from contextforge.domain import (
    RecordDraft,
    SourceType,
    make_doc_parent_id,
    make_doc_source_id,
)
from contextforge.logging_setup import redact_text
from contextforge.sources import RIGHTS_LICENSED, GitDocSource

log = logging.getLogger("contextforge.git_docs")

GIT_TIMEOUT_S = 180
MAX_GIT_OUTPUT_BYTES = 64 * 1024 * 1024
MAX_TREE_ENTRIES = 250_000
SAFE_PATH = re.compile(r"^[A-Za-z0-9_./-]{1,300}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
BLOB_RE = re.compile(r"^[0-9a-f]{40}$")
# mode type sha TAB path  (``git ls-tree -r -z``; no ``-l`` so no per-blob lazy fetches)
TREE_ENTRY = re.compile(rb"^(\d{6}) (blob|tree|commit) ([0-9a-f]{40})\t(.+)$", re.DOTALL)


class GitDocsError(RuntimeError):
    """Safe-to-log failure of the documentation connector."""


class DownloadNotAllowed(GitDocsError):
    """The snapshot is not present locally and ``download`` was not requested."""


class LicenseChanged(GitDocsError):
    """The LICENSE/NOTICE blob at the pinned commit is not the one that was reviewed."""


class CorpusBoundExceeded(GitDocsError):
    """The selection is larger than the configured cap; refusing to silently truncate it."""


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    kind: str
    blob_sha: str
    path: str


@dataclass
class Snapshot:
    source: GitDocSource
    workdir: Path
    commit: str
    commit_time: datetime
    files: list[TreeEntry]
    skipped: Counter[str] = field(default_factory=Counter)
    license_ok: bool = True
    # allowlisted paths present in the tree but not readable as regular files (symlink/executable):
    # their absence from the drafts is NOT evidence of deletion.
    unverifiable_paths: set[str] = field(default_factory=set)


def _git_env(allow_network: bool) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C",
        "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/usr/bin/false",
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    if not allow_network:
        env["GIT_NO_LAZY_FETCH"] = "1"
    for key in ("HTTPS_PROXY", "https_proxy", "SSL_CERT_FILE"):
        if allow_network and key in os.environ:  # honour the user's own proxy/CA setup
            env[key] = os.environ[key]
    return env


def _git(
    workdir: Path,
    args: list[str],
    *,
    network: bool = False,
    stdin: bytes | None = None,
    timeout: int = GIT_TIMEOUT_S,
) -> bytes:
    """Run one fixed-argv git command. Never uses a shell; arguments are not user-controlled."""
    cmd = [
        "git",
        "-c", "core.hooksPath=/dev/null",
        "-c", "core.symlinks=false",
        "-c", "core.fsmonitor=false",
        "-c", "protocol.allow=never",
        "-c", "protocol.https.allow=always",
        "-c", "transfer.fsckObjects=true",
        "-c", "fetch.fsckObjects=true",
        *args,
    ]  # fmt: skip
    try:
        proc = subprocess.run(  # noqa: S603 - argv is fixed above; no shell
            cmd,
            cwd=workdir,
            input=stdin,
            capture_output=True,
            timeout=timeout,
            env=_git_env(network),
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GitDocsError(f"git {args[0]} timed out after {timeout}s") from None
    except FileNotFoundError:
        raise GitDocsError("git is not installed") from None
    if proc.returncode != 0:
        detail = redact_text(proc.stderr.decode("utf-8", "replace"))[:300]
        raise GitDocsError(f"git {args[0]} failed (exit {proc.returncode}): {detail}")
    if len(proc.stdout) > MAX_GIT_OUTPUT_BYTES:
        raise GitDocsError(f"git {args[0]} produced more than {MAX_GIT_OUTPUT_BYTES} bytes")
    return proc.stdout


def snapshot_dir(cache_root: Path, source: GitDocSource) -> Path:
    return cache_root / f"{source.repo.replace('/', '__')}@{source.commit}"


def _has_commit(workdir: Path, commit: str) -> bool:
    if not (workdir / ".git").is_dir():
        return False
    try:
        _git(workdir, ["cat-file", "-e", f"{commit}^{{commit}}"])
    except GitDocsError:
        return False
    return True


def _fetch(source: GitDocSource, workdir: Path) -> None:
    """Shallow, blob-less fetch of exactly the pinned commit (only trees/commit come down)."""
    if not COMMIT_RE.fullmatch(source.commit):
        raise GitDocsError("pinned commit must be a full 40-hex SHA")
    workdir.mkdir(parents=True, exist_ok=True)
    if not (workdir / ".git").is_dir():
        _git(workdir, ["init", "-q"])
        _git(workdir, ["remote", "add", "origin", source.clone_url])
    _git(
        workdir,
        ["fetch", "-q", "--no-tags", "--depth", "1", "--filter=blob:none", "origin", source.commit],
        network=True,
    )


def parse_tree(raw: bytes) -> list[TreeEntry]:
    entries: list[TreeEntry] = []
    for item in raw.split(b"\0"):
        if not item:
            continue
        m = TREE_ENTRY.match(item)
        if not m:
            raise GitDocsError("unparseable tree entry")
        try:
            path = m.group(4).decode("utf-8")
        except UnicodeDecodeError:
            continue  # a non-UTF-8 path can never be in the allowlist
        entries.append(
            TreeEntry(m.group(1).decode(), m.group(2).decode(), m.group(3).decode(), path)
        )
        if len(entries) > MAX_TREE_ENTRIES:
            raise CorpusBoundExceeded("repository tree is larger than the connector's bound")
    return entries


def path_is_selected(source: GitDocSource, path: str) -> bool:
    if not SAFE_PATH.fullmatch(path) or ".." in path.split("/") or path.startswith("/"):
        return False
    if not path.endswith(".md"):
        return False
    if any(path.startswith(p) for p in source.exclude_prefixes):
        return False
    return path in source.include_files or any(path.startswith(p) for p in source.include_prefixes)


def select_entries(
    source: GitDocSource, entries: list[TreeEntry]
) -> tuple[list[TreeEntry], Counter[str]]:
    """Pick the allowlisted regular files. Counts everything skipped, by reason."""
    skipped: Counter[str] = Counter()
    chosen: list[TreeEntry] = []
    for e in entries:
        if e.kind != "blob":
            continue  # trees are traversed by -r; submodules (commit) are never read
        if not path_is_selected(source, e.path):
            continue
        if e.mode != "100644":  # 120000 symlink, 100755 executable, 160000 gitlink
            skipped[f"mode_{e.mode}"] += 1
            continue
        chosen.append(e)
    chosen.sort(key=lambda e: e.path)
    if len(chosen) > source.max_files:
        raise CorpusBoundExceeded(
            f"{len(chosen)} files selected, more than max_files={source.max_files}"
        )
    return chosen, skipped


def _verify_license(source: GitDocSource, entries: list[TreeEntry]) -> None:
    by_path = {e.path: e for e in entries}
    wanted = [(source.license_path, source.license_blob_sha)]
    if source.notice_path and source.notice_blob_sha:
        wanted.append((source.notice_path, source.notice_blob_sha))
    for path, sha in wanted:
        entry = by_path.get(path)
        if entry is None or entry.blob_sha != sha:
            raise LicenseChanged(
                f"{path} at the pinned commit is not the reviewed blob; refusing to ingest"
            )


def open_snapshot(source: GitDocSource, cache_root: Path, *, download: bool) -> Snapshot:
    """Make the pinned snapshot available locally and describe what will be read from it."""
    workdir = snapshot_dir(cache_root, source)
    if not _has_commit(workdir, source.commit):
        if not download:
            raise DownloadNotAllowed(
                f"snapshot {source.repo}@{source.commit[:12]} is not present locally; "
                "re-run with --download to fetch it (read-only, public, no token)"
            )
        _fetch(source, workdir)
    if (
        _git(workdir, ["rev-parse", f"{source.commit}^{{commit}}"]).strip().decode()
        != source.commit
    ):
        raise GitDocsError("fetched object does not match the pinned commit")
    stamp = _git(workdir, ["show", "-s", "--format=%cI", source.commit]).strip().decode()
    commit_time = datetime.fromisoformat(stamp).astimezone(UTC)
    entries = parse_tree(_git(workdir, ["ls-tree", "-r", "-z", "--full-tree", source.commit]))
    _verify_license(source, entries)
    files, skipped = select_entries(source, entries)
    if not files:
        raise GitDocsError("no files matched the allowlisted paths")
    if download:  # materialise exactly the selected blobs in one batched request
        patterns = "\n".join("/" + e.path for e in files) + "\n"
        _git(workdir, ["sparse-checkout", "set", "--no-cone", "--stdin"], stdin=patterns.encode())
        _git(workdir, ["checkout", "-q", "--detach", source.commit], network=True)
    unverifiable = {
        e.path
        for e in entries
        if e.kind == "blob" and path_is_selected(source, e.path) and e.mode != "100644"
    }
    return Snapshot(
        source, workdir, source.commit, commit_time, files, skipped, unverifiable_paths=unverifiable
    )


def read_blobs(snap: Snapshot) -> tuple[dict[str, str], Counter[str]]:
    """Read the selected blobs from the local object store (never the network)."""
    sizes_raw = _git(
        snap.workdir,
        ["cat-file", "--batch-check"],
        stdin="".join(f"{e.blob_sha}\n" for e in snap.files).encode(),
    ).decode()
    sizes: dict[str, int] = {}
    for line in sizes_raw.splitlines():
        parts = line.split()
        if len(parts) != 3 or parts[1] != "blob":
            raise GitDocsError("a selected blob is missing from the local snapshot")
        sizes[parts[0]] = int(parts[2])
    skipped: Counter[str] = Counter()
    wanted = [e for e in snap.files if sizes[e.blob_sha] <= snap.source.max_blob_bytes]
    skipped["too_large"] = len(snap.files) - len(wanted)
    raw = _git(
        snap.workdir,
        ["cat-file", "--batch"],
        stdin="".join(f"{e.blob_sha}\n" for e in wanted).encode(),
    )
    out: dict[str, str] = {}
    pos = 0
    for e in wanted:
        nl = raw.index(b"\n", pos)
        sha, kind, size_s = raw[pos:nl].decode().split()
        size = int(size_s)
        data = raw[nl + 1 : nl + 1 + size]
        pos = nl + 1 + size + 1
        if sha != e.blob_sha or kind != "blob" or len(data) != size:
            raise GitDocsError("unexpected cat-file output")
        if hashlib.sha1(b"blob %d\0" % size + data, usedforsecurity=False).hexdigest() != sha:
            raise GitDocsError("blob content does not match its git object ID")
        try:
            out[e.path] = data.decode("utf-8")
        except UnicodeDecodeError:
            skipped["not_utf8"] += 1
    return out, skipped


@dataclass
class BuildResult:
    drafts: list[RecordDraft]
    documents: list[dict[str, Any]]
    stats: dict[str, int]
    manifest: dict[str, Any]


def build_drafts(
    snap: Snapshot, contents: dict[str, str], extra_skipped: Counter[str]
) -> BuildResult:
    src = snap.source
    limits = ChunkLimits()
    drafts: list[RecordDraft] = []
    documents: list[dict[str, Any]] = []
    stats: Counter[str] = Counter()
    for path in sorted(contents):
        blob = next(e.blob_sha for e in snap.files if e.path == path)
        doc = extract_sections(
            contents[path],
            flavor=src.flavor,
            fallback_title=Path(path).stem.replace("-", " ").title(),
            limits=limits,
        )
        stats["redactions"] += doc.redactions
        stats["dropped_empty_sections"] += doc.dropped_empty
        stats["pages_truncated"] += int(doc.page_truncated)
        stats["pages_section_capped"] += int(doc.sections_capped)
        parent_id = make_doc_parent_id(src.repo, path)
        n = 0
        for idx, ch in enumerate(doc.chunks):
            drafts.append(
                RecordDraft(
                    source_id=make_doc_source_id(src.repo, path, ch.anchor, ch.part),
                    source_key=src.source_key,
                    source_type=SourceType.DOC_SECTION,
                    source_url=src.blob_url(path),
                    title=ch.title,
                    content=ch.text,
                    source_updated_at=snap.commit_time,
                    # Opaque, source-defined. Includes the commit (the URL is commit-pinned and
                    # is part of the hashed payload) and the chunker version (same input and
                    # different chunks would otherwise be a same-version conflict).
                    source_version=f"git:{snap.commit}:blob:{blob}:chunker{CHUNKER_VERSION}",
                    repository_license_spdx=src.repository_license_spdx,
                    repository_license_url=src.repository_license_url,
                    attribution=src.attribution,
                    extra={
                        "repo": src.repo,
                        "path": path,
                        "commit": snap.commit,
                        "blob_sha": blob,
                        "anchor": ch.anchor,
                        "part": ch.part,
                        "parent_id": parent_id,
                        "page_title": doc.page_title,
                        "heading_path": list(ch.heading_path),
                        "section_index": idx,
                        "rights_status": RIGHTS_LICENSED,
                        "content_license_spdx": src.repository_license_spdx,
                        "chunker_version": CHUNKER_VERSION,
                        "source_updated_at_semantics": "snapshot_commit_time",
                    },
                )
            )
            n += 1
        documents.append({"parent_id": parent_id, "path": path, "blob_sha": blob, "sections": n})
    if len({d.source_id for d in drafts}) != len(drafts):
        raise GitDocsError("duplicate section IDs produced; refusing to ingest")
    skipped = snap.skipped + extra_skipped
    fp = hashlib.sha256(
        json.dumps(
            {
                "chunker": CHUNKER_VERSION,
                "docs": [(d["path"], d["blob_sha"], d["sections"]) for d in documents],
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    manifest = {
        "manifest_version": 1,
        "repo": src.repo,
        "commit": snap.commit,
        "commit_time": snap.commit_time.isoformat(),
        "repository_license_spdx": src.repository_license_spdx,
        "license_blob": {"path": src.license_path, "sha": src.license_blob_sha},
        "notice_blob": (
            {"path": src.notice_path, "sha": src.notice_blob_sha} if src.notice_path else None
        ),
        "license_evidence": src.license_evidence,
        "rights_status": src.rights_status,
        "selection": {
            "include_prefixes": list(src.include_prefixes),
            "include_files": list(src.include_files),
            "exclude_prefixes": list(src.exclude_prefixes),
            "review_note": src.review_note,
        },
        "chunker_version": CHUNKER_VERSION,
        "documents": documents,
        "totals": {
            "documents": len(documents),
            "sections": len(drafts),
            "skipped": dict(skipped),
            **dict(stats),
        },
        "corpus_fingerprint_sha256": fp,
        "note": "paths, blob SHAs and counts only; no document text",
    }
    return BuildResult(
        drafts, documents, {**stats, **{f"skipped_{k}": v for k, v in skipped.items()}}, manifest
    )
