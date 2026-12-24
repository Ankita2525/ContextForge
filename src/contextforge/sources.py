"""Fixed allowlist of public sources.

Adding a source is a code change on purpose: each entry records the license
review that justifies ingesting it. Configuration can only *select* from this
list (and tighten caps); it cannot add arbitrary repositories.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from contextforge.domain import PUBLIC_CORPUS_ID, SourceType

# Returned by the public API next to every result list and source description.
CONTENT_NOTICE = (
    "Results mix two kinds of source, told apart by source_type and rights_status. "
    "doc_section: short excerpts of documentation pages from pinned upstream revisions whose "
    "repository licence (MIT / Apache-2.0, see repository_license_*) was reviewed. "
    "github_issue: short excerpts of user-contributed public issues, LOCAL-ONLY and not cleared "
    "for republication; repository_license_* describes the repository's own licence, not the "
    "rights in an individual issue or excerpt, so do not assume issue text is freely "
    "redistributable. Every result links to its original."
)

RIGHTS_SYNTHETIC = "synthetic_sandbox"  # Phase 4: invented demo data, no third-party rights
RIGHTS_LICENSED = "licensed_reviewed"  # repository licence reviewed at the pinned revision
RIGHTS_LOCAL_ONLY = (
    "local_only_unreviewed"  # user-contributed text; publication rights not reviewed
)


@dataclass(frozen=True)
class GitHubRepoSource:
    repo: str  # canonical lower-case "owner/name"
    source_type: SourceType
    # Licence of the *repository* (re-checked against the live GitHub API at ingest time). It is
    # NOT a grant covering individual user-contributed issue text or excerpts.
    repository_license_spdx: str
    repository_license_url: str
    attribution: str
    review_note: str

    @property
    def source_key(self) -> str:
        return f"github:{self.repo}"

    @property
    def corpus_id(self) -> str:
        return PUBLIC_CORPUS_ID  # Phase 1: every allowlisted source feeds the public corpus only


ALLOWED_GITHUB_ISSUE_SOURCES: dict[str, GitHubRepoSource] = {
    "fastapi/fastapi": GitHubRepoSource(
        repo="fastapi/fastapi",
        source_type=SourceType.GITHUB_ISSUE,
        repository_license_spdx="MIT",
        repository_license_url="https://github.com/fastapi/fastapi/blob/master/LICENSE",
        attribution=(
            "Excerpt of a user-contributed GitHub issue from github.com/fastapi/fastapi. "
            "Rights in the issue text remain with its authors; the repository's MIT licence "
            "is not asserted to cover it. See the linked source."
        ),
        review_note=(
            "The repository's own license is MIT (docs/ARCHITECTURE_DECISIONS.md, primary first "
            "source). That is repository-level metadata only: issue text is user-contributed "
            "under GitHub's Terms of Service and is not asserted to be MIT-licensed or freely "
            "redistributable. Only title, a bounded body excerpt, labels, state and timestamps "
            "are kept; author identities, comments and attachments are not stored; every record "
            "links to its source. No external publication of the corpus is approved by this "
            "review."
        ),
    ),
}


def get_github_source(repo: str) -> GitHubRepoSource:
    try:
        return ALLOWED_GITHUB_ISSUE_SOURCES[repo.lower()]
    except KeyError:
        allowed = ", ".join(sorted(ALLOWED_GITHUB_ISSUE_SOURCES))
        raise ValueError(f"repository {repo!r} is not allowlisted (allowed: {allowed})") from None


@dataclass(frozen=True)
class GitDocSource:
    """A documentation tree read from one *pinned* commit of a public Git repository.

    Reuse terms were checked against the upstream LICENSE (and NOTICE) blobs at ``commit``;
    ``license_blob_sha`` is that reviewed blob. The connector refuses to ingest if the blob at
    the pinned commit differs, so a changed licence can never be picked up silently. Only
    ``include_*`` paths are ever read; everything else (release notes naming contributors,
    people pages, testimonials, third-party link lists, API-reference stubs, images) is skipped.
    """

    repo: str  # canonical lower-case "owner/name"
    commit: str  # full 40-hex commit SHA: the snapshot (never a branch name)
    flavor: str  # "mkdocs" | "jekyll": selects the markdown cleaner
    include_prefixes: tuple[str, ...]
    include_files: tuple[str, ...]
    exclude_prefixes: tuple[str, ...]
    repository_license_spdx: str
    license_path: str
    license_blob_sha: str
    notice_path: str | None
    notice_blob_sha: str | None
    license_evidence: str
    attribution: str
    review_note: str
    site_name: str
    rights_status: str = RIGHTS_LICENSED
    max_files: int = 300
    max_blob_bytes: int = 200_000
    skipped_note: str = ""
    extra_notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def source_key(self) -> str:
        return f"gitdocs:{self.repo}"

    @property
    def corpus_id(self) -> str:
        return PUBLIC_CORPUS_ID

    @property
    def clone_url(self) -> str:
        return f"https://github.com/{self.repo}.git"

    @property
    def repository_license_url(self) -> str:
        return f"https://github.com/{self.repo}/blob/{self.commit}/{self.license_path}"

    def blob_url(self, path: str) -> str:
        return f"https://github.com/{self.repo}/blob/{self.commit}/{path}"


ALLOWED_GIT_DOC_SOURCES: dict[str, GitDocSource] = {
    "fastapi/fastapi": GitDocSource(
        repo="fastapi/fastapi",
        commit="7cc661ea2f63568045e62e654fb1f5dc7beabc71",
        flavor="mkdocs",
        include_prefixes=(
            "docs/en/docs/tutorial/",
            "docs/en/docs/advanced/",
            "docs/en/docs/deployment/",
            "docs/en/docs/how-to/",
        ),
        include_files=(
            "docs/en/docs/async.md",
            "docs/en/docs/benchmarks.md",
            "docs/en/docs/environment-variables.md",
            "docs/en/docs/fastapi-cli.md",
            "docs/en/docs/features.md",
            "docs/en/docs/history-design-future.md",
            "docs/en/docs/python-types.md",
            "docs/en/docs/virtual-environments.md",
        ),
        exclude_prefixes=("docs/en/docs/reference/",),
        repository_license_spdx="MIT",
        license_path="LICENSE",
        license_blob_sha="3e92463e6bd522a2a21e5f0a80d8089d6c4be20d",
        notice_path=None,
        notice_blob_sha=None,
        license_evidence=(
            "LICENSE at the pinned commit is the MIT licence (Copyright (c) 2018 Sebastian "
            "Ramirez); docs/en/docs/index.md ends with 'This project is licensed under the terms "
            "of the MIT license.'; no page in the selected paths states another licence."
        ),
        attribution=(
            "FastAPI documentation, (c) 2018 Sebastian Ramirez and FastAPI contributors, MIT "
            "licence, from github.com/fastapi/fastapi at the pinned commit. Excerpts link to the "
            "exact upstream file."
        ),
        review_note=(
            "Selected: tutorial, advanced, deployment, how-to and eight top-level guides. Skipped "
            "on purpose: release-notes (names individual contributors), fastapi-people, "
            "management, contributing, newsletter, external-links, help-fastapi, alternatives and "
            "index (third-party testimonials/quotes with names), translations, reference "
            "(mkdocstrings stubs) and every binary/image. Third-party quotations inside selected "
            "pages, if any, are not separately licensed by this review."
        ),
        site_name="FastAPI documentation",
    ),
    "opensearch-project/documentation-website": GitDocSource(
        repo="opensearch-project/documentation-website",
        commit="08a5949fe06f4037577e6d778b6065c8aebcf282",
        flavor="jekyll",
        include_prefixes=(
            "_query-dsl/full-text/",
            "_vector-search/getting-started/",
            "_vector-search/vector-search-techniques/",
            "_vector-search/filter-search-knn/",
            "_vector-search/ai-search/hybrid-search/",
            "_vector-search/specialized-operations/",
        ),
        include_files=(
            "_vector-search/index.md",
            "_vector-search/creating-vector-index.md",
            "_vector-search/searching-data.md",
            "_vector-search/settings.md",
            "_vector-search/performance-tuning-search.md",
            "_vector-search/performance-tuning-indexing.md",
        ),
        exclude_prefixes=(),
        repository_license_spdx="Apache-2.0",
        license_path="LICENSE",
        license_blob_sha="67db8588217f266eb561f75fae738656325deac9",
        notice_path="NOTICE",
        notice_blob_sha="86cd7e62dab06cea29210d9ec074bcd95866060c",
        license_evidence=(
            "LICENSE at the pinned commit is the Apache License 2.0; README.md states 'This "
            "project is licensed under the Apache 2.0 License' and 'Copyright OpenSearch "
            "contributors'; NOTICE reads 'Copyright OpenSearch contributors.'; no page in the "
            "selected paths states another licence."
        ),
        attribution=(
            "OpenSearch documentation, Copyright OpenSearch contributors, Apache License 2.0, "
            "from github.com/opensearch-project/documentation-website at the pinned commit. "
            "Excerpts are cleaned of Jekyll markup and link to the exact upstream file; OpenSearch "
            "is a trademark of Amazon Web Services and no affiliation is implied."
        ),
        review_note=(
            "Selected: a vector-search and full-text-query subset (getting started, techniques, "
            "filtering, hybrid search, specialised operations, index/search/performance pages and "
            "the full-text query pages). Jekyll front matter, Liquid tags and kramdown attributes "
            "are removed from the text. The rest of the repository (and any file outside the "
            "selected paths) is not read."
        ),
        site_name="OpenSearch documentation",
        max_files=200,
    ),
}


def get_git_doc_source(repo: str) -> GitDocSource:
    try:
        return ALLOWED_GIT_DOC_SOURCES[repo.lower()]
    except KeyError:
        allowed = ", ".join(sorted(ALLOWED_GIT_DOC_SOURCES))
        raise ValueError(f"documentation source {repo!r} is not allowlisted ({allowed})") from None
