"""SYNTHETIC enterprise sandbox data. Everything here is invented for demonstration and tests.

No real company, customer, employee or incident is described. Names are fictional, source URLs
use the reserved ``.invalid`` TLD (RFC 2606) so they can never resolve to a live system, and the
licence field says so. Two independent tenants deliberately reuse the same natural document IDs,
group names and a principal name (``alice``) so isolation tests have something to collide.

Role matrix (who can see what) is generated from this file by ``contextforge sandbox matrix`` and
documented in the README; it is the before/after reference for a future UI.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from contextforge.domain import RecordDraft, SourceType, Visibility

SANDBOX_HOST = "https://sandbox.contextforge.invalid"
SYNTHETIC_ATTRIBUTION = "SYNTHETIC ContextForge sandbox data: invented, no real organisation"
BASE_TIME = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)  # deterministic: seeds never read the clock


@dataclass(frozen=True)
class TenantSpec:
    tenant_id: str
    display_name: str
    principals: dict[str, str]  # principal_id -> display name
    groups: dict[str, str]  # group_id -> display name
    members: dict[str, tuple[str, ...]]  # group_id -> principal_ids
    personas: dict[str, str] = field(default_factory=dict)  # principal_id -> role description


@dataclass(frozen=True)
class DocSpec:
    tenant_id: str
    kind: SourceType
    name: str  # path-like, unique per tenant and kind
    title: str
    content: str
    visibility: Visibility
    acl: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()

    @property
    def source_id(self) -> str:
        return f"{self.kind.value}:{self.name}"


ACME = TenantSpec(
    "acme-eng",
    "Acme Robotics (synthetic)",
    principals={
        "alice": "Alice (engineering lead)",
        "bob": "Bob (engineer)",
        "carol": "Carol (finance partner)",
        "dana": "Dana (contractor)",
    },
    groups={
        "engineering": "Engineering",
        "incident-response": "Incident response",
        "finance": "Finance",
        "project-atlas": "Project Atlas",
    },
    members={
        "engineering": ("alice", "bob"),
        "incident-response": ("alice",),
        "finance": ("carol",),
        "project-atlas": ("alice", "bob"),
    },
    personas={
        "alice": "engineering lead: engineering, incident-response, project-atlas",
        "bob": "engineer: engineering, project-atlas (not incident-response)",
        "carol": "finance partner: finance only",
        "dana": "contractor: no groups (tenant-visible documents only)",
    },
)
GLOBEX = TenantSpec(
    "globex-sec",
    "Globex Analytics (synthetic)",
    principals={
        "alice": "Alice (a different person from Acme's Alice)",
        "erin": "Erin (security analyst)",
        "frank": "Frank (account manager)",
    },
    groups={"engineering": "Engineering", "security": "Security", "finance": "Finance"},
    members={"engineering": ("alice",), "security": ("erin",), "finance": ("frank",)},
    personas={
        "alice": "engineering only (name collides with Acme's alice on purpose)",
        "erin": "security analyst: security",
        "frank": "account manager: finance",
    },
)
TENANTS: tuple[TenantSpec, ...] = (ACME, GLOBEX)

D, T, M = SourceType.SANDBOX_DOC, SourceType.SANDBOX_TICKET, SourceType.SANDBOX_MESSAGE
TEN, RES = Visibility.TENANT, Visibility.RESTRICTED

DOCS: tuple[DocSpec, ...] = (
    # ------------------------------------------------------------------ Acme (synthetic)
    DocSpec(
        "acme-eng",
        D,
        "eng/deploy-runbook",
        "Deployment runbook",
        "Acme services deploy through the staging gate. Run the canary for ten minutes, check the "
        "error budget dashboard and only then promote. A deployment rollback is a one command "
        "revert of the last release tag. Always announce the rollback in the engineering channel.",
        TEN,
        labels=("runbook",),
    ),
    DocSpec(
        "acme-eng",
        D,
        "eng/coding-standards",
        "Coding standards",
        "Acme code reviews require two approvals. Public interfaces carry type annotations and "
        "docstrings. Database migrations are reviewed separately from application changes and "
        "must be reversible before they are merged.",
        TEN,
        labels=("handbook",),
    ),
    DocSpec(
        "acme-eng",
        D,
        "incident/2026-04-cache-outage",
        "Postmortem: cache cluster outage",
        "CONFIDENTIAL synthetic postmortem. The Orion cache cluster lost quorum after a botched "
        "certificate rotation. Customer checkout latency tripled for forty minutes. Root cause: "
        "the rotation script skipped the replica set. Follow-ups: add a quorum alarm and a "
        "deployment rollback drill for the cache tier.",
        RES,
        ("group:incident-response",),
        ("postmortem", "confidential"),
    ),
    DocSpec(
        "acme-eng",
        D,
        "finance/2026-q3-budget",
        "Q3 hardware budget",
        "RESTRICTED synthetic budget memo. The robotics hardware budget for Q3 is capped. "
        "Procurement of servo controllers is approved only after the finance review. Do not "
        "forward outside the finance group.",
        RES,
        ("group:finance",),
        ("budget", "restricted"),
    ),
    DocSpec(
        "acme-eng",
        T,
        "atlas/142",
        "Atlas: migrate scheduler to the new queue",
        "Project Atlas ticket. Move the job scheduler to the durable queue. Blocked on the "
        "deployment rollback tooling. Owner: Alice. Acceptance: no lost jobs during a worker "
        "crash.",
        RES,
        ("group:project-atlas",),
        ("ticket", "atlas"),
    ),
    DocSpec(
        "acme-eng",
        T,
        "atlas/150",
        "Atlas: performance review of the scheduler (private notes)",
        "Private synthetic notes by Alice about scheduler benchmarks and headcount planning. "
        "Visible to Alice only.",
        RES,
        ("user:alice",),
        ("ticket", "private"),
    ),
    DocSpec(
        "acme-eng",
        M,
        "chat/eng-standup-0602",
        "Standup thread",
        "Standup summary: the canary passed, the deployment rollback drill is scheduled for "
        "Friday, and the new engineer starts Monday. Everyone in the company can read this "
        "channel.",
        TEN,
        labels=("chat",),
    ),
    DocSpec(
        "acme-eng",
        D,
        "hr/unassigned-draft",
        "Draft with an empty access list",
        "This synthetic draft has a restricted ACL with no principals at all. Default deny: "
        "nobody can read it through search, whatever their role.",
        RES,
        (),
        ("draft",),
    ),
    # ------------------------------------------------------------------ Globex (synthetic)
    DocSpec(
        "globex-sec",
        D,
        "eng/deploy-runbook",
        "Deployment runbook",
        "Globex deploys analytics jobs nightly. A deployment rollback is performed by restoring "
        "the previous container image from the registry. Globex does not use a canary; the "
        "rollback decision is made by the on-call analyst.",
        TEN,
        labels=("runbook",),
    ),
    DocSpec(
        "globex-sec",
        D,
        "security/pen-test-findings",
        "Penetration test findings",
        "CONFIDENTIAL synthetic findings. The external tester reached the reporting API with a "
        "stale service token. Rotate tokens quarterly. Deployment rollback of the reporting API "
        "was rehearsed.",
        RES,
        ("group:security",),
        ("security", "confidential"),
    ),
    DocSpec(
        "globex-sec",
        D,
        "finance/renewal-pricing",
        "Customer renewal pricing",
        "RESTRICTED synthetic pricing sheet. Renewal discounts for strategic accounts are capped "
        "at twelve percent. Share only with the finance group.",
        RES,
        ("group:finance",),
        ("pricing", "restricted"),
    ),
    DocSpec(
        "globex-sec",
        M,
        "chat/all-hands-0602",
        "All-hands thread",
        "All-hands summary: quarterly priorities, the deployment rollback postmortem review and "
        "the holiday calendar. Visible to everyone at Globex.",
        TEN,
        labels=("chat",),
    ),
)


def draft_for(
    spec: DocSpec,
    *,
    rev: int = 1,
    content: str | None = None,
    visibility: Visibility | None = None,
    acl: tuple[str, ...] | None = None,
) -> RecordDraft:
    """Deterministic draft for ``spec`` at revision ``rev`` (revisions order by timestamp)."""
    vis = visibility or spec.visibility
    principals = (spec.acl if acl is None else acl) if vis is Visibility.RESTRICTED else ()
    when = BASE_TIME + timedelta(hours=rev)
    return RecordDraft(
        source_id=spec.source_id,
        source_key=f"sandbox:{spec.tenant_id}",
        source_type=spec.kind,
        source_url=f"{SANDBOX_HOST}/{spec.tenant_id}/{spec.name}",
        title=spec.title,
        content=content if content is not None else spec.content,
        source_updated_at=when,
        source_version=f"sandbox-rev-{rev}",
        corpus_id=spec.tenant_id,
        visibility=vis,
        acl_principals=principals,
        repository_license_spdx="LicenseRef-synthetic-sandbox",
        repository_license_url=f"{SANDBOX_HOST}/LICENSE",
        attribution=SYNTHETIC_ATTRIBUTION,
        extra={"labels": list(spec.labels), "synthetic": True},
    )


def find(tenant_id: str, name: str) -> DocSpec:
    for d in DOCS:
        if d.tenant_id == tenant_id and d.name == name:
            return d
    raise KeyError(f"unknown synthetic document {tenant_id}/{name}")


def can_read(doc: DocSpec, tenant: TenantSpec, principal: str) -> bool:
    """Expected visibility for the *seed* data. A readable oracle for tests and the matrix."""
    if doc.tenant_id != tenant.tenant_id:
        return False
    if doc.visibility is Visibility.TENANT:
        return True
    groups = {g for g, ms in tenant.members.items() if principal in ms}
    wanted = {f"user:{principal}", *(f"group:{g}" for g in groups)}
    return bool(set(doc.acl) & wanted)
