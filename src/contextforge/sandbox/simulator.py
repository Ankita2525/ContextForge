"""Controlled source simulator for the SYNTHETIC sandbox.

Every operation is a REAL authoritative write (``RecordStore.apply`` / ``tombstone`` and the
access tables), so it emits the same outbox events as any source change and the same worker
projects it. The simulator never touches the public corpus, never writes to a real source, and
never reads the network. Operations are explicit, deterministic and idempotent where noted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from contextforge.access.authority import AccessAuthority
from contextforge.db.store import ApplyOutcome, RecordStore
from contextforge.domain import Visibility, make_record_id
from contextforge.sandbox.catalog import (
    BASE_TIME,
    DOCS,
    TENANTS,
    DocSpec,
    TenantSpec,
    draft_for,
    find,
)


@dataclass(frozen=True)
class OpResult:
    outcome: str
    detail: str


def seed_directory(access: AccessAuthority, tenant: TenantSpec) -> None:
    """Tenants, principals, groups and memberships (idempotent; never removes anything)."""
    access.ensure_tenant(tenant.tenant_id, tenant.display_name)
    for pid, name in tenant.principals.items():
        access.ensure_principal(tenant.tenant_id, pid, name)
    for gid, name in tenant.groups.items():
        access.ensure_group(tenant.tenant_id, gid, name)
    for gid, members in tenant.members.items():
        for pid in members:
            access.add_member(tenant.tenant_id, gid, pid)


def seed(store: RecordStore, access: AccessAuthority) -> dict[str, int]:
    """Seed every synthetic tenant. Idempotent: a second run is all duplicates."""
    counts: dict[str, int] = {}
    for tenant in TENANTS:
        seed_directory(access, tenant)
    for doc in DOCS:
        res = store.apply(draft_for(doc))
        counts[res.outcome.value] = counts.get(res.outcome.value, 0) + 1
    return counts


def _current_rev(store: RecordStore, doc: DocSpec) -> int:
    rec = store.get(doc.tenant_id, doc.source_id)
    if rec is None:
        return 0
    # The revision is encoded in the deterministic timestamp, which survives tombstones too.
    assert rec.draft.source_updated_at is not None
    return int((rec.draft.source_updated_at - BASE_TIME).total_seconds() // 3600)


def update_content(store: RecordStore, tenant_id: str, name: str, content: str) -> OpResult:
    """A source edit: a new revision with different text (same visibility and ACL)."""
    doc = find(tenant_id, name)
    rec = store.get(tenant_id, doc.source_id)
    assert rec is not None, "seed first"
    rev = _current_rev(store, doc) + 1
    res = store.apply(
        draft_for(
            doc,
            rev=rev,
            content=content,
            visibility=rec.draft.visibility,
            acl=rec.draft.acl_principals,
        )
    )
    return OpResult(res.outcome.value, f"rev {rev}")


def set_access(
    store: RecordStore,
    tenant_id: str,
    name: str,
    *,
    visibility: Visibility | None = None,
    acl: tuple[str, ...] | None = None,
) -> OpResult:
    """An ACL / visibility change at the source (a new revision; emits an ``access_change``)."""
    doc = find(tenant_id, name)
    rec = store.get(tenant_id, doc.source_id)
    assert rec is not None, "seed first"
    rev = _current_rev(store, doc) + 1
    vis = visibility if visibility is not None else rec.draft.visibility
    res = store.apply(
        draft_for(
            doc,
            rev=rev,
            content=rec.draft.content,
            visibility=vis,
            acl=rec.draft.acl_principals if acl is None else acl,
        )
    )
    return OpResult(res.outcome.value, f"rev {rev}")


def delete(store: RecordStore, tenant_id: str, name: str) -> OpResult:
    """A source deletion: a tombstone version that no older event can undo."""
    doc = find(tenant_id, name)
    rev = _current_rev(store, doc) + 1
    res = store.tombstone(tenant_id, doc.source_id, BASE_TIME + timedelta(hours=rev))
    return OpResult(res.outcome.value, f"rev {rev}")


def restore(store: RecordStore, tenant_id: str, name: str) -> OpResult:
    """Recovery after a deletion: a genuinely newer revision restores the original document."""
    doc = find(tenant_id, name)
    rev = _current_rev(store, doc) + 1
    res = store.apply(draft_for(doc, rev=rev))
    return OpResult(res.outcome.value, f"rev {rev}")


def record_id(tenant_id: str, name: str) -> str:
    doc = find(tenant_id, name)
    return str(make_record_id(tenant_id, doc.source_id))


__all__ = [
    "ApplyOutcome",
    "OpResult",
    "delete",
    "record_id",
    "restore",
    "seed",
    "seed_directory",
    "set_access",
    "update_content",
]
