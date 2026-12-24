"""Canonical, versioned record model and deterministic identity.

The authority for normalized source state is PostgreSQL. OpenSearch only holds a
derived projection of these records (see ``contextforge.search``).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import unicodedata
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

# Shape of the stored/projected record. v2 (migration 0002) adds corpus-scoped identity,
# explicit ``acl_principals`` and renames ``license_*`` to ``repository_license_*``.
RECORD_SCHEMA_VERSION = 2

# Version of the content-hash recipe. Deliberately NOT bumped by v2: the v2 additions are
# canonicalised so that a record with no ACL hashes exactly as it did under v1, so existing
# rows keep their hashes and no history is rewritten (``acl_principals`` joins the payload
# only when non-empty).
HASH_RECIPE_VERSION = 1

# Fixed UUID namespace for deterministic record IDs. Never change: IDs derive from it.
RECORD_ID_NAMESPACE = uuid.UUID("6f1c2b4e-8a53-5d1e-9c7a-3b2f0e4d5a61")

# Phase 1 reserves exactly one corpus for real public data.
PUBLIC_CORPUS_ID = "public"
CORPUS_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")  # no ':' => cannot forge the ID name below
PRINCIPAL_RE = re.compile(r"^(?:user|group):[a-z0-9][a-z0-9._-]{0,127}$")
MAX_ACL_PRINCIPALS = 64

CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩﻿]")
HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
BLANK_RUNS = re.compile(r"\n{3,}")


class SourceType(StrEnum):
    GITHUB_ISSUE = "github_issue"
    DOC_SECTION = "doc_section"  # Phase 2: a bounded section of a pinned, license-reviewed doc page
    # Phase 4: SYNTHETIC enterprise-sandbox records. Never allowed in the real `public` corpus.
    SANDBOX_DOC = "sandbox_doc"
    SANDBOX_TICKET = "sandbox_ticket"
    SANDBOX_MESSAGE = "sandbox_message"


SANDBOX_SOURCE_TYPES = frozenset(
    {SourceType.SANDBOX_DOC, SourceType.SANDBOX_TICKET, SourceType.SANDBOX_MESSAGE}
)


class Visibility(StrEnum):
    PUBLIC = "public"  # the genuine public corpus only
    TENANT = "tenant"  # any active principal of the record's tenant (Phase 4, sandbox only)
    RESTRICTED = "restricted"  # only principals named by the ACL (direct user or group grant)


class AccessModel(StrEnum):
    PUBLIC = "public"  # everyone, no identity needed
    TENANT = "tenant"  # authenticated member of the record's tenant
    ACL = "acl"  # `acl_principals` grants; an EMPTY list grants nobody (default deny)


_ACCESS_FOR_VISIBILITY = {
    Visibility.PUBLIC: AccessModel.PUBLIC,
    Visibility.TENANT: AccessModel.TENANT,
    Visibility.RESTRICTED: AccessModel.ACL,
}


def make_source_id(source_type: SourceType, owner_repo: str, number: int) -> str:
    """Readable, deterministic natural key, e.g. ``github_issue:fastapi/fastapi#123``."""
    return f"{source_type.value}:{owner_repo.lower()}#{number}"


def make_doc_source_id(repo: str, path: str, anchor: str, part: int = 1) -> str:
    """Deterministic section key, e.g. ``doc_section:fastapi/fastapi:docs/en/docs/x.md#anchor``.

    Stable across commits while the page path and heading anchor are stable. ``part`` > 1 marks
    the continuation of an over-long section (``~p2``...).
    """
    suffix = "" if part == 1 else f"~p{part}"
    return f"{SourceType.DOC_SECTION.value}:{repo.lower()}:{path}#{anchor}{suffix}"


def make_doc_parent_id(repo: str, path: str) -> str:
    """Identity of the *document* (the evaluation unit): path-based, independent of commit."""
    return f"doc:{repo.lower()}:{path}"


def make_record_id(corpus_id: str, source_id: str) -> uuid.UUID:
    """Deterministic, corpus-scoped UUIDv5: same (corpus, source record) => same ID, always.

    The same natural ``source_id`` in two corpora yields two different IDs, so a sandbox or
    tenant record can never collide with, or overwrite, a public one.

    Compatibility: the ``public`` corpus keeps the v1 derivation (UUIDv5 over ``source_id``
    alone) so IDs already stored by migration 0001 and any projected documents stay valid.
    Every other corpus hashes ``corpus:<corpus_id>:<source_id>``. The two name spaces cannot
    overlap: public ``source_id`` values start with a ``<source_type>:`` prefix (enforced by
    ``RecordDraft``), never with ``corpus:``, and corpus IDs cannot contain ``:``.
    The database enforces the real invariant independently: ``UNIQUE (corpus_id, source_id)``.
    """
    if not CORPUS_ID_RE.fullmatch(corpus_id):
        raise ValueError("invalid corpus_id")
    name = source_id if corpus_id == PUBLIC_CORPUS_ID else f"corpus:{corpus_id}:{source_id}"
    return uuid.uuid5(RECORD_ID_NAMESPACE, name)


# Bounded quantifiers keep these linear-ish on hostile input (no catastrophic backtracking).
EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,5}")
SECRET_SHAPES = re.compile(
    r"(?:gh[pousr]_[A-Za-z0-9]{20,255}|github_pat_[A-Za-z0-9_]{20,255}|AKIA[0-9A-Z]{16}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,100}|sk-[A-Za-z0-9_-]{20,200}"
    r"|-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----[\s\S]{0,4000}?"
    r"(?:-----END [A-Z ]{0,30}PRIVATE KEY-----|\Z)"
    r"|(?i:bearer)\s+[A-Za-z0-9._~+/=-]{20,300})"
)


def scrub_sensitive(value: str) -> tuple[str, int]:
    """Replace e-mail addresses and secret-shaped strings. Returns ``(text, replacements)``.

    Best effort data minimization for user-contributed text, not a guarantee that no
    personal or secret data remains. Callers must bound ``len(value)`` first.
    """
    text, n_secret = SECRET_SHAPES.subn("[secret redacted]", value)
    text, n_mail = EMAIL.subn("[email redacted]", text)
    return text, n_secret + n_mail


def clean_text(value: str | None, max_chars: int) -> tuple[str, bool]:
    """Sanitize untrusted text. Returns ``(text, truncated)``.

    Removes control/bidi/zero-width characters and HTML comments (hidden text),
    normalizes to NFC and line endings, and caps length. It does NOT attempt to
    make the text safe to render as HTML: consumers must escape it.
    """
    if not value:
        return "", False
    text = unicodedata.normalize("NFC", value).replace("\r\n", "\n").replace("\r", "\n")
    text = HTML_COMMENT.sub("", text)
    text = CONTROL_CHARS.sub("", text)
    text = BLANK_RUNS.sub("\n\n", text).strip()
    if len(text) > max_chars:
        return text[:max_chars].rstrip(), True
    return text, False


NonEmptyStr = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]


class RecordDraft(BaseModel):
    """A normalized record as produced by a connector, before local versioning.

    ``version_seq`` and timestamps owned by this system are assigned by the store.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: NonEmptyStr
    source_key: NonEmptyStr  # e.g. "github:fastapi/fastapi"; the unit of sync/checkpoint
    source_type: SourceType
    source_url: Annotated[str, StringConstraints(pattern=r"^https://")]
    title: Annotated[str, StringConstraints(max_length=1000)]
    content: str
    source_updated_at: datetime | None
    source_version: NonEmptyStr  # opaque, source-defined; GitHub: issue updated_at
    corpus_id: str = PUBLIC_CORPUS_ID
    visibility: Visibility = Visibility.PUBLIC
    access_model: AccessModel = AccessModel.PUBLIC
    # Reserved (Phase 4 enforces): canonical, sorted, de-duplicated ``user:``/``group:`` principals.
    # Phase 1 only stores and validates them; nothing evaluates them and no restricted data is
    # ingested. Public records must have none.
    acl_principals: tuple[str, ...] = ()
    # License of the *repository/source* as reviewed for the allowlist. It does NOT describe the
    # rights in an individual user-contributed issue or excerpt (see ``attribution``).
    repository_license_spdx: NonEmptyStr
    repository_license_url: Annotated[str, StringConstraints(pattern=r"^https://")]
    attribution: NonEmptyStr
    extra: dict[str, Any] = Field(default_factory=dict)  # small, source-specific, non-personal

    @model_validator(mode="before")
    @classmethod
    def _default_access_model(cls, data: Any) -> Any:
        """``access_model`` follows ``visibility`` unless stated (and a stated value must agree)."""
        if isinstance(data, dict) and "access_model" not in data:
            vis = data.get("visibility", Visibility.PUBLIC)
            with contextlib.suppress(ValueError):  # invalid visibility: field validation reports it
                data = {**data, "access_model": _ACCESS_FOR_VISIBILITY[Visibility(vis)]}
        return data

    @field_validator("corpus_id")
    @classmethod
    def _corpus_id_shape(cls, v: str) -> str:
        if not CORPUS_ID_RE.fullmatch(v):
            raise ValueError("corpus_id must match ^[a-z0-9][a-z0-9_-]{0,62}$")
        return v

    @field_validator("acl_principals", mode="before")
    @classmethod
    def _canonical_acl(cls, v: Any) -> tuple[str, ...]:
        if isinstance(v, str) or not isinstance(v, (list, tuple, set, frozenset)):
            raise ValueError("acl_principals must be a collection of principal strings")
        items = {str(p) for p in v}
        if len(items) > MAX_ACL_PRINCIPALS:
            raise ValueError(f"at most {MAX_ACL_PRINCIPALS} ACL principals")
        for p in items:
            if not PRINCIPAL_RE.fullmatch(p):
                raise ValueError("ACL principals must look like user:<id> or group:<id>")
        return tuple(sorted(items))

    @model_validator(mode="after")
    def _scope_rules(self) -> RecordDraft:
        if not self.source_id.startswith(f"{self.source_type.value}:"):
            raise ValueError("source_id must start with '<source_type>:'")
        if self.corpus_id == PUBLIC_CORPUS_ID and self.visibility is not Visibility.PUBLIC:
            raise ValueError("the public corpus can only hold public records")
        if self.visibility is Visibility.PUBLIC and self.corpus_id != PUBLIC_CORPUS_ID:
            raise ValueError("a non-public corpus can never hold a public record")
        if self.corpus_id == PUBLIC_CORPUS_ID and self.source_type in SANDBOX_SOURCE_TYPES:
            raise ValueError("synthetic sandbox records can never enter the public corpus")
        if self.access_model is not _ACCESS_FOR_VISIBILITY[self.visibility]:
            raise ValueError("access_model does not match visibility")
        if self.visibility is not Visibility.RESTRICTED and self.acl_principals:
            raise ValueError("only restricted records carry ACL principals")
        return self

    @property
    def record_id(self) -> uuid.UUID:
        return make_record_id(self.corpus_id, self.source_id)

    def content_hash(self) -> str:
        """SHA-256 over the canonical payload. Same inputs => same hash across runs.

        ``source_updated_at`` is excluded on purpose: a touched-but-identical
        record is a duplicate, not a new version. ``source_version`` is included
        so the same version with different content is detectable as a conflict.
        """
        payload: dict[str, Any] = {
            "schema": HASH_RECIPE_VERSION,
            "source_id": self.source_id,
            "source_url": self.source_url,
            "title": self.title,
            "content": self.content,
            "source_version": self.source_version,
            "corpus_id": self.corpus_id,
            "visibility": self.visibility.value,
            "access_model": self.access_model.value,
            "license_spdx": self.repository_license_spdx,  # key kept: v1 hash compatibility
            "extra": self.extra,
        }
        if self.acl_principals:  # absent == empty, so v1 hashes of public records are unchanged
            payload["acl_principals"] = list(self.acl_principals)
        blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class StoredRecord(BaseModel):
    """A record as held by the authority, with locally assigned version state."""

    model_config = ConfigDict(frozen=True)

    record_id: uuid.UUID
    draft: RecordDraft
    content_hash: str
    version_seq: int = Field(ge=1)
    tombstoned: bool = False
    ingested_at: datetime
    indexed_at: datetime | None = None
    indexed_version_seq: int | None = None
    indexed_index: str | None = None  # physical index generation that holds indexed_version_seq
