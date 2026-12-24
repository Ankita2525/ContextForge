"""Publication gate (Phase 7): selection, holds, deterministic export, inventory, notices.

Records here are SYNTHETIC test data built on the allowlisted repo names so the existing public
eligibility predicate accepts them; none of this is real upstream text.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from contextforge import publication as pub
from contextforge.domain import StoredRecord
from tests.helpers import make_doc_stored

ROOT = Path(__file__).resolve().parents[2]
REPO = "fastapi/fastapi"


def rec(
    n: int,
    content: str = "Synthetic body text about widgets.",
    parent: str = "a/x.md",
    repo: str = REPO,
    **kw,
) -> StoredRecord:  # type: ignore[no-untyped-def]
    base = make_doc_stored(n, f"Page › Section {n}", content, parent=parent, repo=repo, **kw)
    extra = {**base.draft.extra, "page_title": "Page", "heading_path": ["Page", f"Section {n}"]}
    d = base.draft.model_copy(update={"extra": extra})
    return base.model_copy(update={"draft": d, "content_hash": d.content_hash()})


def snapshots(*repos: str) -> dict[str, dict[str, str]]:
    return {
        r: {"commit_time": "2026-01-01T00:00:00+00:00", "fetched_at": "2026-01-02T00:00:00+00:00"}
        for r in repos
    }


def test_only_eligible_active_records_are_publishable() -> None:
    good = rec(1)
    other_repo = rec(2, repo="example/docs")  # not allowlisted: eligible for nothing
    gone = rec(3, tombstoned=True)
    sel = pub.select_publishable([good, other_repo, gone])
    assert [r.draft.source_id for r in sel.publishable] == [good.draft.source_id]
    assert sel.refused == 2 and sel.held == []


def test_holds_withhold_documents_and_sections_with_reasons() -> None:
    held_doc = rec(4, parent="deployment/cloud.md")
    # build records whose parent/section IDs equal the real hold-list keys
    d = held_doc.draft
    extra = {**d.extra, "parent_id": "doc:fastapi/fastapi:docs/en/docs/deployment/cloud.md"}
    d2 = d.model_copy(update={"extra": extra})
    held_doc = held_doc.model_copy(update={"draft": d2, "content_hash": d2.content_hash()})
    sec_id = next(iter(pub.HELD_SECTIONS))
    base = rec(5)
    d3 = base.draft.model_copy(update={"source_id": sec_id})
    held_sec = base.model_copy(update={"draft": d3, "content_hash": d3.content_hash()})
    keep = rec(6)
    sel = pub.select_publishable([held_doc, held_sec, keep])
    assert [r.draft.source_id for r in sel.publishable] == [keep.draft.source_id]
    assert {r.draft.source_id for r, _ in sel.held} == {d2.source_id, sec_id}
    assert all(reason for _, reason in sel.held)


def test_over_long_section_is_refused_not_truncated() -> None:
    with pytest.raises(pub.PublicationError, match="exceeds"):
        pub.select_publishable([rec(1, content="x" * (pub.MAX_SECTION_CHARS + 1))])


def test_fingerprint_tracks_content_not_order_or_held_records() -> None:
    a, b = rec(1), rec(2)
    assert pub.fingerprint_sections([a, b]) == pub.fingerprint_sections([b, a])
    changed = rec(2, content="Different synthetic body.")
    assert pub.fingerprint_sections([a, b]) != pub.fingerprint_sections([a, changed])
    assert pub.fingerprint_sections([a]) != pub.fingerprint_sections([a, b])


def test_export_is_deterministic_and_minimal() -> None:
    recs = [rec(i, parent=f"g/{i % 3}.md") for i in range(1, 8)]
    e1 = pub.build_export(pub.select_publishable(recs), source_snapshots=snapshots(REPO))
    e2 = pub.build_export(pub.select_publishable(reversed(recs)), source_snapshots=snapshots(REPO))
    assert pub.canonical_json(e1) == pub.canonical_json(e2)
    assert pub.verify_export(e1) == []
    allowed = {
        "sid",
        "source_id",
        "content_hash",
        "doc",
        "anchor",
        "part",
        "section_index",
        "title",
        "content",
        "source_url",
    }
    assert all(set(s) == allowed for s in e1["sections"])
    flat = json.dumps(e1)
    for forbidden in ("acl_principals", "record_id", "embedding", "token", "session", "tenant"):
        assert forbidden not in flat
    assert e1["counts"] == {
        "sections": 7,
        "documents": 3,
        "sources": 1,
        "characters": sum(len(r.draft.content) for r in recs),
    }


@pytest.mark.parametrize(
    "text, expect",
    [
        ("contact me at someone@private-company.io for details", "e-mail"),
        ("contact someone@notexample.com for details", "e-mail"),
        ("token ghp_" + "a" * 30, "secret"),
        ("-----BEGIN RSA PRIVATE KEY-----", "secret"),
    ],
)
def test_forbidden_strings_in_a_section_block_the_export(text: str, expect: str) -> None:
    with pytest.raises(pub.PublicationError, match=expect):
        pub.build_export(
            pub.select_publishable([rec(1, content=text)]), source_snapshots=snapshots(REPO)
        )


def test_documentation_example_email_domains_are_allowed() -> None:
    ok = rec(1, content="Use user@example.com in the example payload.")
    e = pub.build_export(pub.select_publishable([ok]), source_snapshots=snapshots(REPO))
    assert pub.verify_export(e) == []


def test_empty_selection_is_refused() -> None:
    with pytest.raises(pub.PublicationError, match="nothing"):
        pub.build_export(pub.select_publishable([]), source_snapshots={})


@pytest.mark.parametrize(
    "mutate, code",
    [
        (lambda e: e["sections"][0].__setitem__("content", "tampered"), "fingerprint"),
        (lambda e: e["sections"][0].__setitem__("content_hash", "0" * 64), "fingerprint"),
        (lambda e: e.__setitem__("fingerprint_sha256", "0" * 64), "fingerprint"),
        (lambda e: e["sections"][0].__setitem__("doc", 99), "doc_index"),
        (lambda e: e["sections"][0].__setitem__("sid", "deadbeefdead"), "sid"),
        (
            lambda e: e["sections"][0].__setitem__("source_url", "https://example.org/x"),
            "source_url",
        ),
        (lambda e: e["sections"][0].__setitem__("content", "x" * 5000), "content_bounds"),
        (lambda e: e["counts"].__setitem__("sections", 1), "counts"),
        (
            lambda e: e["sections"][0].__setitem__("content", "mail bob@evil.io now"),
            "forbidden_content",
        ),
        (lambda e: e.__setitem__("schema", "other"), "schema"),
    ],
)
def test_verify_export_detects_tampering(mutate, code) -> None:  # type: ignore[no-untyped-def]
    export = pub.build_export(
        pub.select_publishable([rec(i) for i in range(1, 4)]), source_snapshots=snapshots(REPO)
    )
    bad = copy.deepcopy(export)
    mutate(bad)
    assert code in pub.verify_export(bad)


def test_verify_export_flags_held_content_that_slipped_in() -> None:
    export = pub.build_export(pub.select_publishable([rec(1)]), source_snapshots=snapshots(REPO))
    bad = copy.deepcopy(export)
    bad["documents"][0]["parent_id"] = next(iter(pub.HELD_DOCUMENTS))
    assert "held_content_present" in pub.verify_export(bad)


def test_licence_texts_are_the_reviewed_upstream_blobs() -> None:
    out = pub.verify_notice_blobs(ROOT)
    assert set(out) == {"fastapi/fastapi", "opensearch-project/documentation-website"}
    assert "notice_file" in out["opensearch-project/documentation-website"]


def test_a_modified_licence_text_is_refused(tmp_path: Path) -> None:
    shutil.copytree(ROOT / "publication", tmp_path / "publication")
    lic = tmp_path / "publication/notices/fastapi-LICENSE.txt"
    lic.write_bytes(lic.read_bytes() + b"\nextra clause\n")
    with pytest.raises(pub.PublicationError, match="not the reviewed blob"):
        pub.verify_notice_blobs(tmp_path)


def test_notice_document_carries_attribution_licences_and_changes() -> None:
    text = pub.build_notices(ROOT)
    assert "MIT License" in text and "Apache License" in text
    assert "Copyright OpenSearch contributors" in text
    assert "modified excerpts" in text and "trademark" in text.lower()
    assert "no affiliation" in text.lower()


def test_git_blob_sha_matches_git() -> None:
    assert pub.git_blob_sha(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


def _manifest(repo: str, docs: list[tuple[str, str, int]]) -> dict:  # type: ignore[type-arg]
    from contextforge.sources import ALLOWED_GIT_DOC_SOURCES

    return {
        repo: {
            "repo": repo,
            "commit": ALLOWED_GIT_DOC_SOURCES[repo].commit,
            "documents": [
                {"parent_id": f"doc:{repo}:{p}", "path": p, "blob_sha": b, "sections": n}
                for p, b, n in docs
            ],
        }
    }


def test_manifest_cross_check_accepts_matching_and_rejects_drift() -> None:
    r1, r2 = rec(1, parent="a/x.md"), rec(2, parent="a/x.md")
    sel = pub.select_publishable([r1, r2])
    blob = r1.draft.extra["blob_sha"]
    # both records share a document but carry different synthetic blob SHAs -> refused
    with pytest.raises(pub.PublicationError, match="two blob SHAs"):
        pub.verify_against_manifests(sel, _manifest(REPO, [("docs/a/x.md", blob, 2)]))
    ok = pub.select_publishable([r1])
    pub.verify_against_manifests(ok, _manifest(REPO, [("docs/a/x.md", blob, 1)]))
    with pytest.raises(pub.PublicationError, match="blob SHA or section count"):
        pub.verify_against_manifests(ok, _manifest(REPO, [("docs/a/x.md", blob, 2)]))
    with pytest.raises(pub.PublicationError, match="document set"):
        pub.verify_against_manifests(ok, _manifest(REPO, [("docs/other.md", blob, 1)]))


def test_inventory_reports_every_manifest_document_with_status() -> None:
    r1 = rec(1, parent="a/x.md")
    sel = pub.select_publishable([r1])
    inv = pub.build_inventory(
        sel,
        _manifest(
            REPO, [("docs/a/x.md", r1.draft.extra["blob_sha"], 1), ("docs/b/gone.md", "1" * 40, 3)]
        ),
    )
    status = {d["path"]: d for d in inv["documents"]}
    assert status["docs/a/x.md"]["status"] == "published"
    assert (
        status["docs/b/gone.md"]["status"] == "held"
        and status["docs/b/gone.md"]["sections_published"] == 0
    )
    assert inv["counts"]["documents"] == 2
    assert status["docs/a/x.md"]["upstream_url"].startswith(f"https://github.com/{REPO}/blob/")


def test_area_derivation() -> None:
    assert pub.area_of("fastapi/fastapi", "docs/en/docs/tutorial/body.md") == "tutorial"
    assert pub.area_of("fastapi/fastapi", "docs/en/docs/async.md") == "guides"
    assert (
        pub.area_of("opensearch-project/documentation-website", "_vector-search/x/y.md")
        == "vector-search"
    )


def test_publication_command_runs_authority_checks_on_the_public_profile() -> None:
    from contextforge.cli import PUBLIC_AUTHORITY_CHECKED

    assert "publication" in PUBLIC_AUTHORITY_CHECKED


def test_a_section_id_collision_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pub, "sid_for", lambda _source_id: "000000000000")
    sel = pub.select_publishable([rec(1), rec(2)])
    with pytest.raises(pub.PublicationError, match="collision"):
        pub.build_export(sel, source_snapshots=snapshots(REPO))


def test_notices_carry_the_bundled_software_licence() -> None:
    text = pub.build_notices(ROOT)
    assert "Software included in this website" in text
    assert "Meta Platforms, Inc. and affiliates" in text
    for name, version in pub.BUNDLED_SOFTWARE.items():
        assert f"{name} {version}" in text


def test_a_changed_bundled_dependency_version_is_refused(tmp_path: Path) -> None:
    shutil.copytree(ROOT / "publication", tmp_path / "publication")
    (tmp_path / "web").mkdir()
    lock = json.loads((ROOT / "web/package-lock.json").read_text())
    lock["packages"]["node_modules/react"]["version"] = "0.0.1"
    (tmp_path / "web/package-lock.json").write_text(json.dumps(lock))
    with pytest.raises(pub.PublicationError, match="bundled software react"):
        pub.build_notices(tmp_path)
