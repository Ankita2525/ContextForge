"""Publication candidate (Phase 7): which documentation sections may leave this machine.

Rights status in the database (``licensed_reviewed``) means "the repository licence was reviewed
for LOCAL use". It is not authorization to publish. This module is the separate, code-reviewed
gate between the two:

* ``select_publishable`` keeps only sections that satisfy the existing public-eligibility
  predicate AND are not on the explicit hold lists below. Holds are *owner-review* decisions, not
  legal conclusions: material is held when its reuse is permitted but its republication would
  carry endorsement/trademark implications the owner should decide on.
* ``build_export`` produces a deterministic, schema-checked export (sources, documents,
  sections, a content fingerprint) that the static-showcase index builder consumes. Nothing in it
  is derived from issues, sandbox data, sessions, tokens, embeddings or evaluation judgments.
* ``build_inventory`` is the path-level publication inventory: every upstream document with its
  pinned URL, licence, counts and status (published or held, with the reason).
* ``verify_notice_blobs`` re-hashes the committed upstream licence/NOTICE texts against the blob
  SHAs the allowlist pins, so the licence text that will be distributed is the reviewed one.
* ``verify_against_manifests`` cross-checks the export against the frozen per-source manifests
  (document paths, blob SHAs, section counts), an independent record of what the corpus is.

Nothing here talks to the network or writes outside the directory it is given.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from contextforge.domain import StoredRecord
from contextforge.profile import draft_is_public_eligible
from contextforge.sources import ALLOWED_GIT_DOC_SOURCES, GitDocSource

POLICY_VERSION = 1
EXPORT_SCHEMA = "contextforge.publication.export/1"
MAX_SECTION_CHARS = 1800  # the connector's bound; the export refuses anything longer

# Owner-review holds. Each entry names exactly what is withheld and why. A hold is removed only
# by an explicit owner decision recorded in the publication packet, never silently.
_PROMO = (
    "Vendor/sponsor promotional text naming third-party commercial products and companies. The "
    "MIT licence permits copying it, but publishing it under this project's name would republish "
    "endorsements and marketing claims about third parties; held for owner review."
)
_QUOTE = (
    "Opens with a quotation attributed to an unnamed third party (a user's question). Third-party "
    "quotations inside an MIT-licensed page are not separately licensed by the repository licence "
    "review; held for owner review."
)
HELD_DOCUMENTS: dict[str, str] = {
    "doc:fastapi/fastapi:docs/en/docs/deployment/cloud.md": _PROMO,
    "doc:fastapi/fastapi:docs/en/docs/deployment/fastapicloud.md": _PROMO,
}
HELD_SECTIONS: dict[str, str] = {
    "doc_section:fastapi/fastapi:docs/en/docs/tutorial/first-steps.md"
    "#step-5-return-the-content": _PROMO,
    "doc_section:fastapi/fastapi:docs/en/docs/history-design-future.md"
    "#history-design-and-future": _QUOTE,
}

NOTICE_DIR = Path("publication/notices")
# (source repo) -> (licence file name, notice file name or None) under NOTICE_DIR
NOTICE_FILES: dict[str, tuple[str, str | None]] = {
    "fastapi/fastapi": ("fastapi-LICENSE.txt", None),
    "opensearch-project/documentation-website": (
        "opensearch-documentation-website-LICENSE.txt",
        "opensearch-documentation-website-NOTICE.txt",
    ),
}

# Third-party software bundled into the distributed JavaScript (runtime only). All three packages
# carry the same MIT licence text (Meta Platforms, Inc. and affiliates); the text is committed and
# the versions are checked against web/package-lock.json, so a dependency change cannot leave the
# distributed notice stale.
SOFTWARE_NOTICE_FILE = "software-react-LICENSE.txt"
BUNDLED_SOFTWARE: dict[str, str] = {"react": "19.3.1", "react-dom": "19.3.1", "scheduler": "0.28.0"}

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,5}")
_SECRET = re.compile(
    r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,}|-----BEGIN [A-Z ]{0,30}PRIVATE KEY)"
)


class PublicationError(RuntimeError):
    """The candidate does not satisfy the publication contract (message is safe to print)."""


def git_blob_sha(data: bytes) -> str:
    """The git object ID of ``data`` as a blob (what the allowlist pins)."""
    return hashlib.sha1(  # noqa: S324  # git object identity, not a security hash
        b"blob %d\0" % len(data) + data
    ).hexdigest()


def sid_for(source_id: str) -> str:
    """Short, stable, non-secret section ID used in permalinks (collision-checked on export)."""
    return hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------- selection
@dataclass(frozen=True)
class Selection:
    publishable: list[StoredRecord]
    held: list[tuple[StoredRecord, str]]  # (record, reason)
    refused: int  # records that were not even eligible for the local public profile


def select_publishable(records: Iterable[StoredRecord]) -> Selection:
    """Split documentation records into publishable / held / refused. Pure and deterministic."""
    ok: list[StoredRecord] = []
    held: list[tuple[StoredRecord, str]] = []
    refused = 0
    for rec in sorted(records, key=lambda r: r.draft.source_id):
        d = rec.draft
        if rec.tombstoned or not draft_is_public_eligible(d):
            refused += 1
            continue
        if len(d.content) > MAX_SECTION_CHARS:
            raise PublicationError(f"section exceeds {MAX_SECTION_CHARS} characters")
        parent = str(d.extra.get("parent_id", ""))
        reason = HELD_SECTIONS.get(d.source_id) or HELD_DOCUMENTS.get(parent)
        if reason:
            held.append((rec, reason))
        else:
            ok.append(rec)
    return Selection(ok, held, refused)


def _fingerprint(rows: Iterable[tuple[str, str, str, str]]) -> str:
    """Hash of (source_id, authority content hash, exported title+text digest), sorted by source_id.

    Binding the exported text itself (not only the authority hash) means any edit to what would be
    distributed changes the fingerprint, and ``verify_export`` can detect it from the export alone.
    """
    h = hashlib.sha256()
    for source_id, content_hash, title, content in sorted(rows):
        text = hashlib.sha256(f"{title}\n{content}".encode()).hexdigest()
        h.update(f"{source_id}\t{content_hash}\t{text}\n".encode())
    return h.hexdigest()


def fingerprint_sections(records: Sequence[StoredRecord]) -> str:
    """Content fingerprint of a publication candidate.

    Independent of timestamps and of how the browser index is encoded: it changes iff a published
    section's identity, authority hash, title or text changes.
    """
    return _fingerprint(
        (r.draft.source_id, r.content_hash, r.draft.title, r.draft.content) for r in records
    )


# ---------------------------------------------------------------------------- notices
def read_notice(root: Path, name: str) -> bytes:
    p = (root / NOTICE_DIR / name).resolve()
    if root.resolve() not in p.parents:
        raise PublicationError("notice path escapes the repository")
    return p.read_bytes()


def verify_notice_blobs(root: Path) -> dict[str, dict[str, str]]:
    """Re-hash the committed upstream licence/NOTICE texts against the allowlist's pinned blobs."""
    out: dict[str, dict[str, str]] = {}
    for repo, src in ALLOWED_GIT_DOC_SOURCES.items():
        lic_name, notice_name = NOTICE_FILES[repo]
        lic_sha = git_blob_sha(read_notice(root, lic_name))
        if lic_sha != src.license_blob_sha:
            raise PublicationError(f"{repo}: licence text is not the reviewed blob")
        entry = {"license_file": lic_name, "license_blob_sha": lic_sha}
        if notice_name is not None:
            n_sha = git_blob_sha(read_notice(root, notice_name))
            if n_sha != src.notice_blob_sha:
                raise PublicationError(f"{repo}: NOTICE text is not the reviewed blob")
            entry |= {"notice_file": notice_name, "notice_blob_sha": n_sha}
        elif src.notice_blob_sha is not None:
            raise PublicationError(f"{repo}: a reviewed NOTICE exists but no file is configured")
        out[repo] = entry
    return out


MODIFICATION_STATEMENT = (
    "These are modified excerpts, not the upstream documents. Changes made by ContextForge: the "
    "documentation pages were split into sections of at most 1,800 characters; YAML front matter, "
    "Liquid/Jinja template tags, kramdown attribute lines, HTML comments and HTML tags were "
    "removed; link and image syntax was reduced to its text; control and bidirectional characters "
    "were stripped; e-mail addresses and secret-shaped strings would be redacted; section titles "
    "were composed as 'page title > heading'; and the text was tokenised into a search index. No "
    "other edits were made. Each result links to the exact upstream file at the pinned commit."
)


def verify_bundled_software(root: Path) -> None:
    """The bundled runtime packages must be exactly the versions the notice names."""
    lock = json.loads((root / "web" / "package-lock.json").read_text())["packages"]
    for name, version in BUNDLED_SOFTWARE.items():
        if lock.get(f"node_modules/{name}", {}).get("version") != version:
            raise PublicationError(f"bundled software {name} is not {version} in package-lock.json")


def build_notices(root: Path) -> str:
    """The NOTICE document distributed with the artifact: attribution, licence texts, changes."""
    verify_notice_blobs(root)
    verify_bundled_software(root)
    parts = [
        "ContextForge snapshot search: third-party notices",
        "=" * 49,
        "",
        MODIFICATION_STATEMENT,
        "",
        "Trademarks: FastAPI, OpenSearch and other names appearing in the excerpts belong to "
        "their respective owners. No "
        "affiliation with or endorsement by the upstream projects is implied.",
        "",
    ]
    for repo in sorted(ALLOWED_GIT_DOC_SOURCES):
        src: GitDocSource = ALLOWED_GIT_DOC_SOURCES[repo]
        lic_name, notice_name = NOTICE_FILES[repo]
        parts += [
            "-" * 72,
            f"{src.site_name}  ({src.repo} @ {src.commit})",
            f"Licence: {src.repository_license_spdx}. {src.attribution}",
            f"Upstream licence file: {src.repository_license_url}",
            "",
            read_notice(root, lic_name).decode("utf-8").rstrip(),
            "",
        ]
        if notice_name:
            parts += [
                "NOTICE file of the upstream project:",
                "",
                read_notice(root, notice_name).decode("utf-8").rstrip(),
                "",
            ]
    parts += [
        "-" * 72,
        "Software included in this website (runtime): "
        + ", ".join(f"{n} {v}" for n, v in BUNDLED_SOFTWARE.items())
        + ". Licence: MIT.",
        "",
        read_notice(root, SOFTWARE_NOTICE_FILE).decode("utf-8").rstrip(),
        "",
    ]
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------------------- export
def _doc_row(rec: StoredRecord) -> dict[str, Any]:
    x = rec.draft.extra
    return {
        "parent_id": x["parent_id"],
        "repo": x["repo"],
        "path": x["path"],
        "blob_sha": x["blob_sha"],
        "page_title": x["page_title"],
        "area": area_of(x["repo"], x["path"]),
    }


def _section_row(rec: StoredRecord, doc_index: Mapping[str, int]) -> dict[str, Any]:
    d, x = rec.draft, rec.draft.extra
    return {
        "sid": sid_for(d.source_id),
        "source_id": d.source_id,  # private build input: not part of the browser artifact
        "content_hash": rec.content_hash,  # likewise; `publication verify` re-derives from it
        "doc": doc_index[x["parent_id"]],
        "anchor": x["anchor"],
        "part": x["part"],
        "section_index": x["section_index"],
        "title": d.title,
        "content": d.content,
        "source_url": d.source_url,
    }


def _scan_forbidden(sections: Sequence[Mapping[str, Any]]) -> None:
    """Defence in depth: an e-mail address or secret shape in text we would distribute is fatal."""
    for s in sections:
        text = f"{s['title']}\n{s['content']}"
        if _SECRET.search(text):
            raise PublicationError("secret-shaped string in a section")
        for m in _EMAIL.finditer(text):
            # documentation examples use reserved example domains; anything else needs review
            domain = m.group(0).rsplit("@", 1)[1].lower()
            if domain not in {"example.com", "example.org"}:
                raise PublicationError("e-mail address in a section")


def build_export(
    sel: Selection, *, source_snapshots: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """The deterministic export. ``source_snapshots`` carries per-repo fetch/commit times."""
    if not sel.publishable:
        raise PublicationError("nothing to publish")
    docs: dict[str, dict[str, Any]] = {}
    for rec in sel.publishable:
        docs.setdefault(rec.draft.extra["parent_id"], _doc_row(rec))
    ordered = sorted(docs.values(), key=lambda d: d["parent_id"])
    doc_index = {d["parent_id"]: i for i, d in enumerate(ordered)}
    sections = [_section_row(r, doc_index) for r in sel.publishable]
    sids = [s["sid"] for s in sections]
    if len(set(sids)) != len(sids):
        raise PublicationError("section ID collision")
    _scan_forbidden(sections)
    repos = sorted({d["repo"] for d in ordered})
    sources = []
    for repo in repos:
        src = ALLOWED_GIT_DOC_SOURCES[repo]
        snap = source_snapshots[repo]
        sources.append(
            {
                "repo": repo,
                "site_name": src.site_name,
                "commit": src.commit,
                "commit_time": snap["commit_time"],
                "fetched_at": snap["fetched_at"],
                "license_spdx": src.repository_license_spdx,
                "license_url": src.repository_license_url,
                "license_blob_sha": src.license_blob_sha,
                "notice_blob_sha": src.notice_blob_sha,
                "attribution": src.attribution,
                "repo_url": f"https://github.com/{repo}",
            }
        )
    fp = fingerprint_sections(sel.publishable)
    return {
        "schema": EXPORT_SCHEMA,
        "policy_version": POLICY_VERSION,
        "fingerprint_sha256": fp,
        "counts": {
            "sections": len(sections),
            "documents": len(ordered),
            "sources": len(sources),
            "characters": sum(len(s["content"]) for s in sections),
        },
        "sources": sources,
        "documents": ordered,
        "sections": sections,
    }


# ---------------------------------------------------------------------------- inventory
def area_of(repo: str, path: str) -> str:
    """Coarse content area used for the UI filter and the inventory (derived from the path)."""
    if repo == "fastapi/fastapi":
        parts = path.split("/")  # docs/en/docs/<area>/...
        return parts[3] if len(parts) > 4 else "guides"
    return path.split("/")[0].lstrip("_")  # _vector-search/... -> vector-search


def build_inventory(sel: Selection, manifests: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Path-level inventory of every upstream document in scope and what happens to it."""
    pub = Counter(r.draft.extra["parent_id"] for r in sel.publishable)
    hold = Counter(r.draft.extra["parent_id"] for r, _ in sel.held)
    reasons: dict[str, set[str]] = {}
    for r, why in sel.held:
        reasons.setdefault(r.draft.extra["parent_id"], set()).add(why)
    rows = []
    for repo in sorted(manifests):
        src = ALLOWED_GIT_DOC_SOURCES[repo]
        for doc in manifests[repo]["documents"]:
            pid = doc["parent_id"]
            n_pub, n_held = pub.get(pid, 0), hold.get(pid, 0)
            status = "held" if n_pub == 0 else ("partially_held" if n_held else "published")
            rows.append(
                {
                    "repo": repo,
                    "path": doc["path"],
                    "area": area_of(repo, doc["path"]),
                    "upstream_url": src.blob_url(doc["path"]),
                    "blob_sha": doc["blob_sha"],
                    "licence": src.repository_license_spdx,
                    "sections_total": doc["sections"],
                    "sections_published": n_pub,
                    "sections_held": n_held,
                    "status": status,
                    "hold_reasons": sorted(reasons.get(pid, set())),
                }
            )
    by_status = Counter(r["status"] for r in rows)
    return {
        "schema": "contextforge.publication.inventory/1",
        "policy_version": POLICY_VERSION,
        "counts": {
            "documents": len(rows),
            "documents_by_status": dict(sorted(by_status.items())),
            "sections_published": sum(r["sections_published"] for r in rows),
            "sections_held": sum(r["sections_held"] for r in rows),
            "records_refused_as_ineligible": sel.refused,
        },
        "documents": rows,
    }


def verify_against_manifests(sel: Selection, manifests: Mapping[str, Mapping[str, Any]]) -> None:
    """Independent cross-check: the records equal what the frozen per-source manifests describe."""
    seen: dict[str, dict[str, Any]] = {}
    for rec in [*sel.publishable, *(r for r, _ in sel.held)]:
        x = rec.draft.extra
        e = seen.setdefault(x["parent_id"], {"blob": x["blob_sha"], "n": 0, "commit": x["commit"]})
        if e["blob"] != x["blob_sha"]:
            raise PublicationError("one document carries two blob SHAs")
        e["n"] += 1
    expected = {}
    for repo, m in manifests.items():
        if m["commit"] != ALLOWED_GIT_DOC_SOURCES[repo].commit:
            raise PublicationError(f"{repo}: manifest commit differs from the allowlist")
        for doc in m["documents"]:
            expected[doc["parent_id"]] = {"blob": doc["blob_sha"], "n": doc["sections"]}
    if set(seen) != set(expected):
        raise PublicationError("document set differs from the frozen manifests")
    for pid, e in expected.items():
        if seen[pid]["blob"] != e["blob"] or seen[pid]["n"] != e["n"]:
            raise PublicationError(
                "a document's blob SHA or section count differs from the manifest"
            )


def load_manifests(root: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for p in sorted((root / "eval" / "manifests").glob("*.manifest.json")):
        m = json.loads(p.read_text())
        out[m["repo"]] = m
    return out


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON bytes (sorted keys, no whitespace, UTF-8, trailing newline)."""
    return (
        json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode()


def read_documentation_records(conn: Any) -> list[StoredRecord]:
    """All active documentation sections, read in ONE read-only REPEATABLE READ snapshot."""
    from psycopg.rows import dict_row

    from contextforge.db.store import row_to_stored

    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        cur = conn.cursor(row_factory=dict_row)
        cur.execute(
            "SELECT * FROM records WHERE corpus_id = 'public' AND source_type = 'doc_section' "
            "AND NOT tombstoned ORDER BY source_id"
        )
        return [row_to_stored(r) for r in cur.fetchall()]


def source_snapshots(records: Iterable[StoredRecord]) -> dict[str, dict[str, str]]:
    """Per repository: the snapshot commit time and when this system fetched/ingested it."""
    out: dict[str, dict[str, str]] = {}
    for rec in records:
        repo = str(rec.draft.extra.get("repo"))
        t = rec.draft.source_updated_at
        if t is None:
            raise PublicationError("a documentation record has no snapshot commit time")
        e = out.setdefault(
            repo, {"commit_time": t.isoformat(), "fetched_at": rec.ingested_at.isoformat()}
        )
        if e["commit_time"] != t.isoformat():
            raise PublicationError("one repository has two snapshot commit times")
        e["fetched_at"] = max(e["fetched_at"], rec.ingested_at.isoformat())
    return out


def verify_export(export: Mapping[str, Any]) -> list[str]:
    """Re-check an export file from its own contents. Returns problem codes ([] == consistent)."""
    problems: list[str] = []
    if export.get("schema") != EXPORT_SCHEMA:
        return ["schema"]
    sections = export.get("sections", [])
    docs = export.get("documents", [])
    sources = {s["repo"]: s for s in export.get("sources", [])}
    held_ids = set(HELD_SECTIONS)
    held_docs = set(HELD_DOCUMENTS)
    seen: set[str] = set()
    for s in sorted(sections, key=lambda r: r["source_id"]):
        if s["sid"] != sid_for(s["source_id"]) or s["sid"] in seen:
            problems.append("sid")
        seen.add(s["sid"])
        if not 0 <= s["doc"] < len(docs):
            problems.append("doc_index")
            continue
        doc = docs[s["doc"]]
        src = sources.get(doc["repo"])
        if src is None or not s["source_url"].startswith(
            f"https://github.com/{doc['repo']}/blob/{src['commit']}/{doc['path']}"
        ):
            problems.append("source_url")
        if s["source_id"] in held_ids or doc["parent_id"] in held_docs:
            problems.append("held_content_present")
        if len(s["content"]) > MAX_SECTION_CHARS or not s["content"].strip():
            problems.append("content_bounds")
    rows = ((s["source_id"], s["content_hash"], s["title"], s["content"]) for s in sections)
    if _fingerprint(rows) != export.get("fingerprint_sha256"):
        problems.append("fingerprint")
    counts = export.get("counts", {})
    if counts.get("sections") != len(sections) or counts.get("documents") != len(docs):
        problems.append("counts")
    try:
        _scan_forbidden(sections)
    except PublicationError:
        problems.append("forbidden_content")
    return sorted(set(problems))
