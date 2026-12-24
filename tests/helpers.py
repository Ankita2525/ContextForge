"""Shared test helpers. Everything here is test-only."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

FIXTURES = Path(__file__).parent / "fixtures" / "github"
API = "https://api.github.com"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


class FakeGitHub:
    """Programmable stand-in for api.github.com used with ``httpx.MockTransport``.

    Serves the SYNTHETIC fixtures. Records every request so tests can assert on parameters,
    headers and counts.
    """

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.repo = load_fixture("repo_fastapi.json")
        self.pages: list[list[Any]] = [
            load_fixture("issues_page1.json"),
            load_fixture("issues_page2.json"),
        ]
        self.remaining = 50
        self.reset = 2_000_000_000.0
        self.etag: str | None = 'W/"fixture-etag-1"'
        self.responder: Callable[[httpx.Request], httpx.Response | None] | None = None
        self.repo_status = 200

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = {
            "x-ratelimit-limit": "60",
            "x-ratelimit-remaining": str(self.remaining),
            "x-ratelimit-reset": str(int(self.reset)),
        }
        h.update(extra or {})
        return h

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.responder is not None:
            custom = self.responder(request)
            if custom is not None:
                return custom
        path = request.url.path
        self.remaining = max(0, self.remaining - 1)
        if path == "/repos/fastapi/fastapi":
            if self.repo_status != 200:
                return httpx.Response(self.repo_status, headers=self._headers())
            return httpx.Response(200, json=self.repo, headers=self._headers())
        if path == "/repos/fastapi/fastapi/issues":
            page = int(request.url.params.get("page", "1"))
            inm = request.headers.get("if-none-match")
            if page == 1 and inm and inm == self.etag:
                return httpx.Response(304, headers=self._headers())
            items = self.pages[page - 1]
            extra: dict[str, str] = {}
            if page < len(self.pages):
                extra["link"] = f'<{API}/repos/fastapi/fastapi/issues?page={page + 1}>; rel="next"'
            if page == 1 and self.etag:
                extra["etag"] = self.etag
            return httpx.Response(200, json=items, headers=self._headers(extra))
        return httpx.Response(404, headers=self._headers())

    def issue_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith("/issues")]


def make_stored(
    n: int,
    title: str,
    content: str,
    *,
    version_seq: int = 1,
    corpus_id: str = "public",
    visibility: str = "public",
    tombstoned: bool = False,
    repo: str = "fastapi/fastapi",
    state: str = "open",
    version: str | None = None,
):
    """Build a StoredRecord for index tests. Content is SYNTHETIC test data."""
    from datetime import UTC, datetime

    from contextforge.domain import RecordDraft, SourceType, StoredRecord, Visibility

    d = RecordDraft(
        source_id=f"github_issue:{repo}#{n}",
        source_key=f"github:{repo}",
        source_type=SourceType.GITHUB_ISSUE,
        source_url=f"https://github.com/{repo}/issues/{n}",
        title=title,
        content=content,
        source_updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        source_version=version or f"v{version_seq}",
        corpus_id=corpus_id,
        visibility=Visibility(visibility),
        repository_license_spdx="MIT",
        repository_license_url="https://example.test/LICENSE",
        attribution="synthetic test record",
        extra={"repo": repo, "number": n, "state": state, "labels": [], "comments": 0},
    )
    return StoredRecord(
        record_id=d.record_id,
        draft=d,
        content_hash=d.content_hash(),
        version_seq=version_seq,
        tombstoned=tombstoned,
        ingested_at=datetime(2026, 1, 2, tzinfo=UTC),
    )


def synthetic_issue(n: int, updated_at: str) -> dict[str, Any]:
    """A minimal SYNTHETIC issue object accepted by the connector's normalizer."""
    return {
        "number": n,
        "title": f"[SYNTHETIC FIXTURE] issue {n}",
        "body": f"synthetic body {n}",
        "state": "open",
        "labels": [],
        "comments": 0,
        "created_at": updated_at,
        "updated_at": updated_at,
        "closed_at": None,
        "html_url": f"https://github.com/fastapi/fastapi/issues/{n}",
    }


def serve_feed(gh: FakeGitHub, items: list[dict[str, Any]], per_page: int = 2) -> None:
    """Make ``gh`` serve ``items`` like the real issues endpoint: honours ``since`` (inclusive,
    on updated_at), ``direction`` and pagination, with a Link header carrying the full query.
    SYNTHETIC data; the listing is recomputed on every request, so tests can mutate ``items``.
    """

    def respond(request: httpx.Request) -> httpx.Response | None:
        if request.url.path != "/repos/fastapi/fastapi/issues":
            return None
        q = request.url.params
        since = q.get("since")
        rows = [i for i in items if since is None or i["updated_at"] >= since]
        rows.sort(
            key=lambda i: (i["updated_at"], i["number"]), reverse=q.get("direction") == "desc"
        )
        page = int(q.get("page", "1"))
        size = int(q.get("per_page", str(per_page)))
        chunk = rows[(page - 1) * size : page * size]
        gh.remaining = max(0, gh.remaining - 1)
        extra: dict[str, str] = {}
        if page * size < len(rows):
            nxt = httpx.QueryParams({**dict(q), "page": str(page + 1)})
            extra["link"] = f'<{API}/repos/fastapi/fastapi/issues?{nxt}>; rel="next"'
        return httpx.Response(200, json=chunk, headers=gh._headers(extra))

    gh.responder = respond


# ----------------------------------------------------------------------- git snapshot builder
def make_git_snapshot(
    tmp_path: Any,
    files: dict[str, bytes],
    *,
    commit_date: str = "2026-03-04T05:06:07+00:00",
    modes: dict[str, int] | None = None,
    symlinks: dict[str, str] | None = None,
    repo: str = "example/docs",
    max_blob_bytes: int = 10_000,
    flavor: str = "mkdocs",
):  # type: ignore[no-untyped-def]
    """Build a REAL local git repository (SYNTHETIC content) laid out like a connector cache.

    Returns ``(GitDocSource, cache_root)``; ``open_snapshot(src, cache_root, download=False)``
    then works with real git and no network.
    """
    import os
    import subprocess
    from pathlib import Path

    from contextforge.connectors.git_docs import snapshot_dir
    from contextforge.sources import GitDocSource

    root = Path(tmp_path)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_AUTHOR_DATE": commit_date, "GIT_COMMITTER_DATE": commit_date,
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
    }  # fmt: skip

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=work, env=env, check=True, capture_output=True, text=True
        ).stdout.strip()

    work = root / f"work-{len(list(root.iterdir()))}"
    work.mkdir()
    git("init", "-q")
    (work / "LICENSE").write_text("Synthetic license text for tests\n")
    for rel, data in files.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_bytes(data)
    for rel, mode in (modes or {}).items():
        os.chmod(work / rel, mode)
    for rel, target in (symlinks or {}).items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).symlink_to(target)
    git("add", "-A")
    git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "snapshot")
    commit, lic = git("rev-parse", "HEAD"), git("rev-parse", "HEAD:LICENSE")
    src = GitDocSource(
        repo=repo, commit=commit, flavor=flavor, include_prefixes=("docs/",), include_files=(),
        exclude_prefixes=(), repository_license_spdx="MIT", license_path="LICENSE",
        license_blob_sha=lic, notice_path=None, notice_blob_sha=None, license_evidence="synthetic",
        attribution="[SYNTHETIC FIXTURE] attribution", review_note="synthetic", site_name="x",
        max_blob_bytes=max_blob_bytes,
    )  # fmt: skip
    cache = root / "cache"
    cache.mkdir(exist_ok=True)
    work.rename(snapshot_dir(cache, src))
    return src, cache


def make_doc_stored(
    n: int,
    title: str,
    content: str,
    *,
    parent: str | None = None,
    version_seq: int = 1,
    corpus_id: str = "public",
    visibility: str = "public",
    tombstoned: bool = False,
    repo: str = "example/docs",
):  # type: ignore[no-untyped-def]
    """A documentation-section StoredRecord. Content is SYNTHETIC test data.

    For an ALLOWLISTED ``repo`` the provenance is internally consistent with the pinned source
    (pinned commit, licence, URLs, ids, reviewed rights), so the record is eligible for the public
    profile; any other ``repo`` (the default) is deliberately NOT allowlisted."""
    from datetime import UTC, datetime

    from contextforge.domain import RecordDraft, SourceType, StoredRecord, Visibility
    from contextforge.sources import ALLOWED_GIT_DOC_SOURCES

    pinned = ALLOWED_GIT_DOC_SOURCES.get(repo)
    commit = pinned.commit if pinned else "a" * 40
    spdx = pinned.repository_license_spdx if pinned else "MIT"
    license_url = (
        pinned.repository_license_url
        if pinned
        else f"https://github.com/{repo}/blob/{commit}/LICENSE"
    )
    parent_path = parent or f"p{n}.md"
    d = RecordDraft(
        source_id=f"doc_section:{repo}:docs/{parent_path}#s{n}",
        source_key=f"gitdocs:{repo}",
        source_type=SourceType.DOC_SECTION,
        source_url=f"https://github.com/{repo}/blob/{commit}/docs/{parent_path}",
        title=title,
        content=content,
        source_updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        source_version=f"git:{commit}:blob:{n:040d}:chunker1",
        corpus_id=corpus_id,
        visibility=Visibility(visibility),
        repository_license_spdx=spdx,
        repository_license_url=license_url,
        attribution="synthetic test record",
        extra={
            "repo": repo, "path": f"docs/{parent_path}", "anchor": f"s{n}", "part": 1,
            "parent_id": f"doc:{repo}:docs/{parent_path}", "section_index": n,
            "rights_status": "licensed_reviewed", "content_license_spdx": spdx,
            "commit": commit, "blob_sha": f"{n:040d}",
        },
    )  # fmt: skip
    return StoredRecord(
        record_id=d.record_id, draft=d, content_hash=d.content_hash(), version_seq=version_seq,
        tombstoned=tombstoned, ingested_at=datetime(2026, 1, 2, tzinfo=UTC),
    )  # fmt: skip


def persist(store, recs):  # type: ignore[no-untyped-def]
    """Write ``recs`` to the real PostgreSQL authority and return the STORED records.

    Phase 4: every online result is verified against PostgreSQL, so a record that is only in the
    index is (correctly) never returned. Tests that exercise the HTTP API must persist first.
    """
    from datetime import UTC, datetime

    out = []
    for r in recs:
        store.apply(r.draft)
        if r.tombstoned:
            store.tombstone(r.draft.corpus_id, r.draft.source_id, datetime(2026, 1, 2, tzinfo=UTC))
        got = store.get(r.draft.corpus_id, r.draft.source_id)
        assert got is not None
        out.append(got)
    return out
