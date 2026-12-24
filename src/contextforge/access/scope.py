"""The trusted, server-built scope of one retrieval. It is never parsed from a request.

A ``SearchScope`` is constructed only from (a) the constant public scope or (b) a ``Principal``
resolved from the authority. There is deliberately no constructor from strings a client sent.
It tells the engine what to *prefilter* on; it is a candidate-narrowing optimisation. The final
authorization decision is made again, from the authority, in ``retrieval.verify``.
"""

from __future__ import annotations

from dataclasses import dataclass

from contextforge.access.policy import Principal
from contextforge.domain import PUBLIC_CORPUS_ID


@dataclass(frozen=True)
class SearchScope:
    corpus_id: str
    tenant_scoped: bool  # False: the reserved public corpus, no identity involved
    acl_principals: tuple[str, ...] = ()  # ``user:``/``group:`` strings that may match restricted

    @property
    def label(self) -> str:
        return "public" if not self.tenant_scoped else "sandbox"

    @classmethod
    def public(cls) -> SearchScope:
        return cls(PUBLIC_CORPUS_ID, False, ())

    @classmethod
    def for_principal(cls, principal: Principal) -> SearchScope:
        return cls(principal.tenant_id, True, principal.acl_principals)


PUBLIC_SCOPE = SearchScope.public()
