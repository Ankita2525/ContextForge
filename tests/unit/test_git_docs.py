"""Documentation connector against a REAL local git repository built in a temp directory.

The repository content is SYNTHETIC (written by these tests). Network fetching is never exercised
here (``protocol.allow=never`` would refuse a local URL anyway); the live path is covered by the
operator-run ``contextforge ingest git-docs --download`` and the integration suite.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from contextforge.connectors import git_docs
from contextforge.connectors.git_docs import (
    CorpusBoundExceeded,
    DownloadNotAllowed,
    GitDocsError,
    LicenseChanged,
    TreeEntry,
    build_drafts,
    open_snapshot,
    parse_tree,
    path_is_selected,
    read_blobs,
    select_entries,
    snapshot_dir,
)
from contextforge.domain import SourceType
from contextforge.sources import GitDocSource
from tests.helpers import make_git_snapshot

COMMIT_DATE = "2026-03-04T05:06:07+00:00"
ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_AUTHOR_DATE": COMMIT_DATE, "GIT_COMMITTER_DATE": COMMIT_DATE,
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
}  # fmt: skip

PAGE = (
    "# Guide\n\n"
    + "Intro paragraph with enough words to be kept as a real section. " * 3
    + (
        "\n\n## Details\n\n"
        + "More detail that is long enough to remain its own section here. " * 6
    )
)


def run(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=ENV, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[GitDocSource, Path]:
    return make_git_snapshot(
        tmp_path,
        {
            "docs/guide.md": PAGE.encode(),
            "docs/other.md": ("# Other\n\n" + "Another page, long enough to stay. " * 8).encode(),
            "docs/big.md": ("# Big\n\n" + "x " * 50_000).encode(),
            "docs/latin1.md": b"# Bad\n\n\xff\xfe not utf-8 \xff",
            "docs/run.md": ("# Exec\n\nAn executable markdown file " * 5).encode(),
            "docs/skip.txt": b"not markdown",
            "private/secret.md": b"# Not allowlisted\n\nOutside the selected prefix.",
        },
        modes={"docs/run.md": 0o755},
        symlinks={"docs/link.md": "/etc/hosts"},
    )


def test_selection_reads_only_regular_allowlisted_markdown(repo: tuple[GitDocSource, Path]) -> None:
    src, cache = repo
    snap = open_snapshot(src, cache, download=False)
    paths = [e.path for e in snap.files]
    assert paths == ["docs/big.md", "docs/guide.md", "docs/latin1.md", "docs/other.md"]
    assert "docs/link.md" not in paths  # symlink (120000) never followed
    assert "docs/run.md" not in paths  # executable (100755) never read
    assert "private/secret.md" not in paths and "docs/skip.txt" not in paths
    assert snap.skipped == {"mode_120000": 1, "mode_100755": 1}
    assert snap.commit == src.commit
    assert snap.commit_time == datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)


def test_blobs_are_hash_verified_and_size_and_encoding_bounded(
    repo: tuple[GitDocSource, Path],
) -> None:
    src, cache = repo
    snap = open_snapshot(src, cache, download=False)
    contents, skipped = read_blobs(snap)
    assert set(contents) == {"docs/guide.md", "docs/other.md"}
    assert skipped == {"too_large": 1, "not_utf8": 1}  # nothing silently dropped
    assert contents["docs/guide.md"] == PAGE


def test_a_missing_snapshot_is_never_downloaded_without_the_flag(
    repo: tuple[GitDocSource, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, _ = repo

    def boom(*a: Any, **k: Any) -> None:
        raise AssertionError("network fetch attempted")

    monkeypatch.setattr(git_docs, "_fetch", boom)
    with pytest.raises(DownloadNotAllowed, match="--download"):
        open_snapshot(src, tmp_path / "empty-cache", download=False)


def test_a_changed_license_blob_refuses_ingestion(repo: tuple[GitDocSource, Path]) -> None:
    src, cache = repo
    with pytest.raises(LicenseChanged):
        open_snapshot(replace(src, license_blob_sha="0" * 40), cache, download=False)
    with pytest.raises(LicenseChanged):  # a reviewed NOTICE that is absent is also refused
        open_snapshot(
            replace(src, notice_path="NOTICE", notice_blob_sha="1" * 40), cache, download=False
        )


def test_file_count_bound_refuses_instead_of_truncating(repo: tuple[GitDocSource, Path]) -> None:
    src, cache = repo
    with pytest.raises(CorpusBoundExceeded):
        open_snapshot(replace(src, max_files=2), cache, download=False)


def test_drafts_have_deterministic_ids_provenance_and_versions(
    repo: tuple[GitDocSource, Path],
) -> None:
    src, cache = repo
    snap = open_snapshot(src, cache, download=False)
    contents, skipped = read_blobs(snap)
    a = build_drafts(snap, contents, skipped)
    b = build_drafts(snap, contents, skipped)
    assert [d.content_hash() for d in a.drafts] == [d.content_hash() for d in b.drafts]
    assert a.manifest["corpus_fingerprint_sha256"] == b.manifest["corpus_fingerprint_sha256"]
    d = a.drafts[0]
    assert d.source_type is SourceType.DOC_SECTION and d.corpus_id == "public"
    assert d.source_id.startswith("doc_section:example/docs:docs/guide.md#")
    assert d.source_url == f"https://github.com/example/docs/blob/{src.commit}/docs/guide.md"
    assert d.source_updated_at == snap.commit_time  # snapshot commit time, labelled in extra
    assert d.extra["source_updated_at_semantics"] == "snapshot_commit_time"
    assert d.extra["parent_id"] == "doc:example/docs:docs/guide.md"
    assert d.extra["rights_status"] == "licensed_reviewed" and d.extra["commit"] == src.commit
    blob = run(snapshot_dir(cache, src), "rev-parse", f"{src.commit}:docs/guide.md")
    assert d.source_version == f"git:{src.commit}:blob:{blob}:chunker1"
    assert len({x.source_id for x in a.drafts}) == len(a.drafts)
    assert a.manifest["totals"]["documents"] == 2
    blob_text = repr(a.manifest)
    assert "Intro paragraph" not in blob_text and "More detail" not in blob_text  # no source text
    assert a.manifest["totals"]["skipped"] == {
        "mode_120000": 1,
        "mode_100755": 1,
        "too_large": 1,
        "not_utf8": 1,
    }


@pytest.mark.parametrize(
    "path",
    ["../etc/passwd.md", "docs/../../x.md", "/abs/x.md", "docs/a b.md", "docs/x;rm.md", "docs/é.md",
     "docs/x.MD", "docs/x.md.exe", "docs/\nx.md", "docs/" + "a" * 300 + ".md"],
)  # fmt: skip
def test_unsafe_or_off_allowlist_paths_are_never_selected(
    path: str, repo: tuple[GitDocSource, Path]
) -> None:
    assert not path_is_selected(repo[0], path)


def test_selected_paths_follow_prefix_and_exclusion_rules(repo: tuple[GitDocSource, Path]) -> None:
    src = replace(
        repo[0],
        include_prefixes=("docs/",),
        exclude_prefixes=("docs/ref/",),
        include_files=("README.md",),
    )
    assert path_is_selected(src, "docs/a/b.md") and path_is_selected(src, "README.md")
    assert not path_is_selected(src, "docs/ref/api.md") and not path_is_selected(src, "other/a.md")


def test_gitlinks_and_trees_are_ignored_and_modes_are_counted(
    repo: tuple[GitDocSource, Path],
) -> None:
    src = repo[0]
    entries = [
        TreeEntry("160000", "commit", "a" * 40, "docs/submodule.md"),
        TreeEntry("100644", "blob", "b" * 40, "docs/ok.md"),
        TreeEntry("100755", "blob", "c" * 40, "docs/exec.md"),
        TreeEntry("120000", "blob", "d" * 40, "docs/link.md"),
    ]
    chosen, skipped = select_entries(src, entries)
    assert [e.path for e in chosen] == ["docs/ok.md"]
    assert skipped == {"mode_100755": 1, "mode_120000": 1}


def test_tree_parser_rejects_garbage() -> None:
    good = b"100644 blob " + b"a" * 40 + b"\tdocs/x.md\0"
    assert parse_tree(good)[0].path == "docs/x.md"
    with pytest.raises(GitDocsError):
        parse_tree(b"not a tree entry\0")


def test_git_is_invoked_without_shell_hooks_global_config_or_lazy_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append({"cmd": cmd, **kw})
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setattr(git_docs.subprocess, "run", fake_run)
    git_docs._git(tmp_path, ["cat-file", "-e", "x"])
    git_docs._git(tmp_path, ["fetch", "origin"], network=True)
    offline, online = seen
    for call in seen:
        cmd = call["cmd"]
        assert (
            call["env"]["GIT_CONFIG_GLOBAL"] == "/dev/null"
            and call["env"]["GIT_TERMINAL_PROMPT"] == "0"
        )
        assert "core.hooksPath=/dev/null" in cmd and "core.symlinks=false" in cmd
        assert "protocol.allow=never" in cmd and "protocol.https.allow=always" in cmd
        assert "fetch.fsckObjects=true" in cmd
        assert call.get("shell") is not True and isinstance(cmd, list)
    assert offline["env"]["GIT_NO_LAZY_FETCH"] == "1" and "HTTPS_PROXY" not in offline["env"]
    assert "GIT_NO_LAZY_FETCH" not in online["env"] and online["env"]["HTTPS_PROXY"].startswith(
        "http://"
    )


def test_pinned_sources_use_full_commit_shas_and_reviewed_license_blobs() -> None:
    from contextforge.sources import ALLOWED_GIT_DOC_SOURCES

    for src in ALLOWED_GIT_DOC_SOURCES.values():
        assert len(src.commit) == 40 and set(src.commit) <= set("0123456789abcdef")
        assert len(src.license_blob_sha) == 40 and src.repository_license_spdx in {
            "MIT",
            "Apache-2.0",
        }
        assert src.repository_license_url.startswith(
            f"https://github.com/{src.repo}/blob/{src.commit}/"
        )
        assert src.clone_url == f"https://github.com/{src.repo}.git"
        assert src.rights_status == "licensed_reviewed" and src.license_evidence
