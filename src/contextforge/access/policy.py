"""The single authorization decision. Pure: no I/O, no clock, no defaults that grant access.

Inputs are *authority* facts only (a record read from PostgreSQL and a principal resolved from
PostgreSQL in the same snapshot). Nothing from the search index, the request body, query string or
headers ever reaches this function.

Rules (default deny; every unlisted combination is denied):

* **public viewer** (no identity): the record must be in the reserved ``public`` corpus, publicly
  visible, under the ``public`` access model, with an empty ACL.
* **tenant viewer**: the record must be in the viewer's *own* tenant corpus (never ``public``),
  then either ``tenant`` visibility (any active member of that tenant), or ``restricted``
  visibility with the viewer's ``user:<id>`` or one of their current ``group:<id>`` named in the
  ACL. An empty restricted ACL grants nobody. A tenant corpus can never hold public records.
* tombstoned records are never authorized.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from contextforge.domain import PUBLIC_CORPUS_ID, AccessModel, StoredRecord, Visibility


@dataclass(frozen=True)
class Principal:
    """A server-resolved identity: who the session belongs to, in which tenant, in which groups."""

    tenant_id: str
    principal_id: str
    groups: tuple[str, ...]  # current memberships, from the same snapshot as the record read
    session_id: uuid.UUID | None = None

    @property
    def acl_principals(self) -> tuple[str, ...]:
        """The ACL principal strings that grant this viewer access, sorted and de-duplicated."""
        return tuple(sorted({f"user:{self.principal_id}", *(f"group:{g}" for g in self.groups)}))


def is_authorized(record: StoredRecord, viewer: Principal | None) -> bool:
    d = record.draft
    if record.tombstoned:
        return False
    if viewer is None:
        return (
            d.corpus_id == PUBLIC_CORPUS_ID
            and d.visibility is Visibility.PUBLIC
            and d.access_model is AccessModel.PUBLIC
            and not d.acl_principals
        )
    if d.corpus_id == PUBLIC_CORPUS_ID or d.corpus_id != viewer.tenant_id:
        return False  # the public corpus is a different scope; another tenant is never visible
    if d.visibility is Visibility.TENANT and d.access_model is AccessModel.TENANT:
        return not d.acl_principals
    if d.visibility is Visibility.RESTRICTED and d.access_model is AccessModel.ACL:
        return bool(set(d.acl_principals) & set(viewer.acl_principals))
    return False
