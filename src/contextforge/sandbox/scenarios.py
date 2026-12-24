"""Named before/after scenarios over the synthetic sandbox (reference cases for a future UI).

Each scenario has an ``apply`` and a ``recover`` operation made of real authoritative writes
(source edits, ACL changes, group membership changes, deletions). Group-membership scenarios take
effect at the NEXT verification with no reindexing; content/ACL/delete scenarios change a record
version, so they become searchable (or suppressed) as the worker projects them, and are
suppressed immediately by verification while the index is stale.
"""

from __future__ import annotations

from dataclasses import dataclass

from contextforge.access.authority import AccessAuthority
from contextforge.db.store import RecordStore
from contextforge.domain import Visibility
from contextforge.sandbox import simulator as sim

ACME = "acme-eng"


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    persona: str  # who observes the change
    query: str  # what they would search
    before: str
    after: str


SCENARIOS: dict[str, Scenario] = {
    "group-removal": Scenario(
        "group-removal",
        "Bob is removed from the project-atlas group.",
        "acme-eng/bob",
        "scheduler durable queue",
        "Bob finds the restricted Atlas ticket (group:project-atlas).",
        "Bob no longer finds it at the next request; no reindex is involved.",
    ),
    "acl-revoke": Scenario(
        "acl-revoke",
        "The Atlas ticket ACL is narrowed to user:alice only.",
        "acme-eng/bob",
        "scheduler durable queue",
        "Bob finds the ticket through his group.",
        "Bob is denied as soon as the new version is authoritative, even while the index is stale.",
    ),
    "document-delete": Scenario(
        "document-delete",
        "The confidential cache-outage postmortem is deleted at the source.",
        "acme-eng/alice",
        "cache cluster quorum outage",
        "Alice finds the postmortem through incident-response.",
        "Nobody finds it; an old replayed upsert cannot bring it back.",
    ),
    "content-update": Scenario(
        "content-update",
        "The deployment runbook is edited (adds a freeze window).",
        "acme-eng/dana",
        "deployment freeze window",
        "The old text is served; the new phrase is not found.",
        "The new text is served once projected; a stale index version is suppressed meanwhile.",
    ),
    "visibility-widen": Scenario(
        "visibility-widen",
        "The Q3 budget memo is made tenant-visible by mistake (an access WIDENING).",
        "acme-eng/dana",
        "hardware budget servo controllers",
        "Dana (no groups) cannot find the finance memo.",
        "Dana can find it once the new version is authoritative; recover narrows it back.",
    ),
}

_UPDATED = (
    "Acme services deploy through the staging gate. A deployment freeze window applies every "
    "Friday afternoon. Run the canary for ten minutes, check the error budget dashboard and "
    "only then promote. A deployment rollback is a one command revert of the last release tag."
)


def run(name: str, action: str, store: RecordStore, access: AccessAuthority) -> sim.OpResult:
    """``action`` is ``apply`` or ``recover``."""
    if name not in SCENARIOS or action not in ("apply", "recover"):
        raise KeyError("unknown scenario or action")
    on = action == "apply"
    if name == "group-removal":
        changed = (
            access.remove_member(ACME, "project-atlas", "bob")
            if on
            else access.add_member(ACME, "project-atlas", "bob")
        )
        return sim.OpResult("changed" if changed else "unchanged", "membership")
    if name == "acl-revoke":
        acl = ("user:alice",) if on else ("group:project-atlas",)
        return sim.set_access(store, ACME, "atlas/142", acl=acl)
    if name == "document-delete":
        name_ = "incident/2026-04-cache-outage"
        return sim.delete(store, ACME, name_) if on else sim.restore(store, ACME, name_)
    if name == "content-update":
        from contextforge.sandbox.catalog import find

        text = _UPDATED if on else find(ACME, "eng/deploy-runbook").content
        return sim.update_content(store, ACME, "eng/deploy-runbook", text)
    # visibility-widen
    if on:
        return sim.set_access(
            store, ACME, "finance/2026-q3-budget", visibility=Visibility.TENANT, acl=()
        )
    return sim.set_access(
        store,
        ACME,
        "finance/2026-q3-budget",
        visibility=Visibility.RESTRICTED,
        acl=("group:finance",),
    )
