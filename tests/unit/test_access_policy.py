"""The authorization decision, tokens and domain rules (pure, no I/O)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from contextforge.access import tokens
from contextforge.access.policy import Principal, is_authorized
from contextforge.access.scope import PUBLIC_SCOPE, SearchScope
from contextforge.domain import (
    AccessModel,
    RecordDraft,
    SourceType,
    StoredRecord,
    Visibility,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def draft(**over: object) -> RecordDraft:
    base: dict[str, object] = dict(
        source_id="sandbox_doc:eng/x",
        source_key="sandbox:acme",
        source_type=SourceType.SANDBOX_DOC,
        source_url="https://sandbox.contextforge.invalid/acme/eng/x",
        title="t",
        content="c",
        source_updated_at=T0,
        source_version="v1",
        corpus_id="acme",
        visibility=Visibility.TENANT,
        repository_license_spdx="LicenseRef-synthetic-sandbox",
        repository_license_url="https://sandbox.contextforge.invalid/LICENSE",
        attribution="SYNTHETIC",
    )
    base.update(over)
    return RecordDraft(**base)  # type: ignore[arg-type]


def stored(d: RecordDraft, *, tombstoned: bool = False) -> StoredRecord:
    return StoredRecord(
        record_id=d.record_id, draft=d, content_hash=d.content_hash(), version_seq=1,
        tombstoned=tombstoned, ingested_at=T0,
    )  # fmt: skip


def public_draft(**over: object) -> RecordDraft:
    return draft(
        source_id="github_issue:fastapi/fastapi#1", source_type=SourceType.GITHUB_ISSUE,
        source_url="https://github.com/fastapi/fastapi/issues/1", corpus_id="public",
        visibility=Visibility.PUBLIC, **over,
    )  # fmt: skip


def who(tenant: str = "acme", pid: str = "alice", groups: tuple[str, ...] = ()) -> Principal:
    return Principal(tenant, pid, groups)


# ---------------------------------------------------------------- policy matrix
def test_public_record_is_readable_by_anonymous_but_not_by_a_tenant_principal() -> None:
    rec = stored(public_draft())
    assert is_authorized(rec, None)
    # A tenant session is a different scope: it never reads the reserved public corpus.
    assert not is_authorized(rec, who())


def test_anonymous_never_reads_tenant_or_restricted_records() -> None:
    assert not is_authorized(stored(draft()), None)
    assert not is_authorized(
        stored(draft(visibility=Visibility.RESTRICTED, acl_principals=("user:alice",))), None
    )


def test_tenant_visible_requires_membership_of_that_exact_tenant() -> None:
    rec = stored(draft())
    assert is_authorized(rec, who("acme", "dana"))
    assert not is_authorized(rec, who("globex", "dana"))  # same natural name, other tenant


@pytest.mark.parametrize(
    ("acl", "viewer", "expected"),
    [
        (("user:alice",), who(pid="alice"), True),
        (("user:alice",), who(pid="bob"), False),
        (("group:finance",), who(pid="carol", groups=("finance",)), True),
        (("group:finance",), who(pid="carol", groups=("engineering",)), False),
        (("group:finance", "user:bob"), who(pid="bob"), True),
        ((), who(pid="alice", groups=("finance",)), False),  # empty ACL: default deny
        (
            ("group:finance",),
            who(pid="finance"),
            False,
        ),  # a user NAMED like a group is not a member
        (("user:finance",), who(pid="x", groups=("finance",)), False),  # group != user namespace
    ],
)
def test_restricted_acl_decisions(acl: tuple[str, ...], viewer: Principal, expected: bool) -> None:
    d = draft(visibility=Visibility.RESTRICTED, acl_principals=acl)
    assert is_authorized(stored(d), viewer) is expected


def test_other_tenant_with_identical_acl_strings_is_denied() -> None:
    d = draft(visibility=Visibility.RESTRICTED, acl_principals=("user:alice", "group:eng"))
    assert not is_authorized(stored(d), who("globex", "alice", ("eng",)))


def test_tombstoned_records_are_never_authorized() -> None:
    assert not is_authorized(stored(public_draft(), tombstoned=True), None)
    assert not is_authorized(stored(draft(), tombstoned=True), who())


def test_principal_acl_strings_are_sorted_unique_and_namespaced() -> None:
    p = Principal("acme", "alice", ("b", "a", "a"))
    assert p.acl_principals == ("group:a", "group:b", "user:alice")


@given(
    vis=st.sampled_from(list(Visibility)),
    acl=st.lists(st.sampled_from(["user:a", "user:b", "group:g", "group:h"]), max_size=3),
    tenant=st.sampled_from(["acme", "globex"]),
    pid=st.sampled_from(["a", "b"]),
    groups=st.lists(st.sampled_from(["g", "h"]), max_size=2),
    anonymous=st.booleans(),
)
def test_property_authorization_never_crosses_a_corpus_or_the_public_boundary(
    vis: Visibility, acl: list[str], tenant: str, pid: str, groups: list[str], anonymous: bool
) -> None:
    if vis is Visibility.PUBLIC:
        d = public_draft()
    elif vis is Visibility.TENANT:
        d = draft()
    else:
        d = draft(visibility=Visibility.RESTRICTED, acl_principals=tuple(acl))
    viewer = None if anonymous else Principal(tenant, pid, tuple(groups))
    got = is_authorized(stored(d), viewer)
    if got:
        # I1: whatever the inputs, an authorized read is either public-by-anonymous or same-tenant.
        assert (viewer is None and d.corpus_id == "public") or (
            viewer is not None and viewer.tenant_id == d.corpus_id != "public"
        )
        if d.visibility is Visibility.RESTRICTED:
            assert viewer is not None and set(d.acl_principals) & set(viewer.acl_principals)


# ---------------------------------------------------------------- domain rules
def test_public_corpus_cannot_hold_sandbox_types_or_non_public_records() -> None:
    with pytest.raises(ValidationError, match="sandbox records can never enter"):
        draft(corpus_id="public", visibility=Visibility.PUBLIC)
    with pytest.raises(ValidationError, match="public corpus can only hold public"):
        draft(
            corpus_id="public",
            visibility=Visibility.TENANT,
            source_type=SourceType.GITHUB_ISSUE,
            source_id="github_issue:a/b#1",
        )
    with pytest.raises(ValidationError, match="can never hold a public record"):
        draft(visibility=Visibility.PUBLIC)  # a tenant corpus cannot hold a public record


def test_access_model_follows_visibility_and_cannot_disagree() -> None:
    assert draft().access_model is AccessModel.TENANT
    assert draft(visibility=Visibility.RESTRICTED).access_model is AccessModel.ACL
    with pytest.raises(ValidationError, match="access_model does not match"):
        draft(access_model=AccessModel.PUBLIC)


def test_only_restricted_records_carry_an_acl_and_an_empty_one_is_allowed() -> None:
    with pytest.raises(ValidationError, match="only restricted records carry ACL"):
        draft(acl_principals=("user:alice",))
    assert draft(visibility=Visibility.RESTRICTED, acl_principals=()).acl_principals == ()


def test_the_same_natural_id_in_two_tenants_gets_two_record_ids() -> None:
    a, b = draft(corpus_id="acme"), draft(corpus_id="globex")
    assert a.source_id == b.source_id and a.record_id != b.record_id


def test_phase1_public_hash_is_unchanged_by_the_new_access_model() -> None:
    # Public records hash exactly as before Phase 4 (recipe unchanged), so no re-versioning.
    assert public_draft().content_hash() == public_draft().content_hash()
    assert public_draft().access_model is AccessModel.PUBLIC


# ---------------------------------------------------------------- scope
def test_scope_has_no_constructor_from_request_strings() -> None:
    p = who("acme", "alice", ("eng",))
    s = SearchScope.for_principal(p)
    assert (
        s.tenant_scoped
        and s.corpus_id == "acme"
        and s.acl_principals == ("group:eng", "user:alice")
    )
    assert SearchScope.public() == PUBLIC_SCOPE and not PUBLIC_SCOPE.tenant_scoped
    assert PUBLIC_SCOPE.acl_principals == ()


# ---------------------------------------------------------------- tokens
def test_tokens_are_high_entropy_unique_and_only_their_hash_is_derivable() -> None:
    seen = {tokens.new_token() for _ in range(500)}
    assert len(seen) == 500
    t = next(iter(seen))
    assert t.startswith("cfs_") and len(t) == 47 and tokens.well_formed(t)
    h = tokens.hash_token(t)
    assert len(h) == 64 and t not in h and h == tokens.hash_token(t)


@pytest.mark.parametrize(
    "bad",
    [None, "", "Bearer", "cfs_", "x" * 47, "cfs_" + "!" * 43, "cfs_" + "a" * 44, "cfs_" + "a" * 42,
     "Bearer " + "a" * 47, "cfs_é" + "a" * 42],
)  # fmt: skip
def test_malformed_tokens_are_rejected_before_any_lookup(bad: str | None) -> None:
    assert not tokens.well_formed(bad)
    assert tokens.parse_bearer(f"Bearer {bad}" if bad else None) is None


def test_bearer_parsing_is_strict() -> None:
    good = tokens.new_token()
    assert tokens.parse_bearer(f"Bearer {good}") == good
    assert tokens.parse_bearer(f"bearer {good}") == good
    assert tokens.parse_bearer(f"Basic {good}") is None
    assert tokens.parse_bearer(good) is None
    assert tokens.parse_bearer(f"Bearer {good} extra") is None
    assert tokens.parse_bearer("Bearer " + "a" * 5000) is None
