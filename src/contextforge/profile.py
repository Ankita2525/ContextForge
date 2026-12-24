"""Deployment-profile isolation: the documentation-only PUBLIC candidate profile.

A filtered alias is not physical separation, so the public profile is enforced on the data
itself, in layers that fail closed:

1. **Configuration** (``config.Settings``): a public profile must use a database whose *effective*
   libpq destination (after URI query overrides) is named ``*_public``, an index alias starting
   ``cfpub-``, never the development ports, and no GitHub credential. Cross-profile
   misconfiguration is a startup error.
2. **Authority** (this module): the public database carries a ``profile_lock`` row, DB-level
   constraints that admit ONLY allowlisted, rights-reviewed, provenance-consistent public
   documentation, and triggers that forbid any row in the tenancy, session or audit tables.
   ``verify_public_guard`` checks that those guards still exist, are enabled and unchanged (digest);
   ``verify_public_authority`` additionally re-checks the physical CONTENTS.
3. **Serving index**: ``verify_public_index`` resolves the alias to its physical index, rejects
   alias filters/routing and counts, in the PHYSICAL index, the documents that are not eligible
   public documentation (all shards must answer). ``verify_endpoints`` requires every reachable
   configured endpoint to belong to the same (optionally named) cluster.
4. **Every request** (``retrieval.verify.AuthorityGate(profile="public")``): inside the same
   verification snapshot the guard is re-checked and every candidate record must satisfy the
   eligibility predicate, or it is suppressed before snippets, ranking, pagination or evidence.

Boundary, stated honestly: this defends against mistakes, drift and bugs in this code and its
tooling, and it makes a violation visible and fail-closed. It does not defend against a malicious
PostgreSQL superuser (who can rewrite the guards and the digest together, or run with
``session_replication_role = replica``), nor against an OpenSearch operator who replaces documents
between two readiness probes (per-request verification still re-reads the authority). It is a
LOCAL candidate profile, not a deployment, and says nothing about a public host.

Messages that leave the process are generic (codes only: no corpus names, counts of other
corpora, provenance or credentials).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Sequence
from typing import Any

import psycopg

from contextforge.domain import AccessModel, RecordDraft, SourceType, StoredRecord, Visibility
from contextforge.sources import ALLOWED_GIT_DOC_SOURCES, RIGHTS_LICENSED, GitDocSource

log = logging.getLogger("contextforge.profile")

LOCK_TABLE = "profile_lock"
TENANCY_TABLES = ("tenants", "principals", "groups", "group_members", "sessions", "access_audit")
ALLOWED_SOURCE_KEYS = frozenset(s.source_key for s in ALLOWED_GIT_DOC_SOURCES.values())
GUARD_CONSTRAINTS = {
    "records_public_profile_only": "records",
    "sync_state_public_profile_only": "sync_state",
}
GUARD_TRIGGERS = {f"cf_public_forbid_{t}": t for t in TENANCY_TABLES}
GUARD_FUNCTION = "cf_public_profile_forbidden"

Conn = psycopg.Connection[dict[str, Any]]


def _lit(value: str) -> str:
    """A SQL string literal for a value that comes from OUR code (the pinned allowlist)."""
    if "'" in value or "\\" in value or "%" in value:
        raise ValueError("unexpected character in an allowlisted constant")
    return f"'{value}'"


def _provenance_clause(src: GitDocSource) -> str:
    """One allowlisted source: key, repo, pinned commit, ids, URLs and licence must all agree."""
    base = f"https://github.com/{src.repo}/blob/{src.commit}/"
    return (
        f"(source_key = {_lit(src.source_key)}"
        f" AND extra->>'repo' = {_lit(src.repo)}"
        f" AND extra->>'commit' = {_lit(src.commit)}"
        f" AND starts_with(source_id, {_lit(f'doc_section:{src.repo}:')})"
        f" AND starts_with(source_url, {_lit(base)})"
        f" AND repository_license_spdx = {_lit(src.repository_license_spdx)}"
        f" AND repository_license_url = {_lit(src.repository_license_url)}"
        f" AND extra->>'content_license_spdx' = {_lit(src.repository_license_spdx)})"
    )


BASE_SQL = (
    "corpus_id = 'public' AND source_type = 'doc_section' AND visibility = 'public'"
    " AND access_model = 'public' AND cardinality(acl_principals) = 0"
)
PROVENANCE_SQL = (
    "("
    + " OR ".join(
        _provenance_clause(s)
        for s in sorted(ALLOWED_GIT_DOC_SOURCES.values(), key=lambda s: s.repo)
    )
    + ")"
)
RIGHTS_SQL = f"COALESCE(extra->>'rights_status', '') = {_lit(RIGHTS_LICENSED)}"
# NULL (a missing field) must never pass a CHECK: COALESCE it to false.
ELIGIBLE_SQL = f"COALESCE(({BASE_SQL}) AND {PROVENANCE_SQL} AND ({RIGHTS_SQL}), false)"


def draft_is_public_eligible(d: RecordDraft) -> bool:
    """Python mirror of ``ELIGIBLE_SQL`` (used per request and before a copy writes anything)."""
    src = ALLOWED_GIT_DOC_SOURCES.get(str(d.extra.get("repo", "")))
    if src is None or d.source_key != src.source_key:
        return False
    base = f"https://github.com/{src.repo}/blob/{src.commit}/"
    return (
        d.corpus_id == "public"
        and d.source_type is SourceType.DOC_SECTION
        and d.visibility is Visibility.PUBLIC
        and d.access_model is AccessModel.PUBLIC
        and not d.acl_principals
        and d.extra.get("commit") == src.commit
        and d.source_id.startswith(f"doc_section:{src.repo}:")
        and d.source_url.startswith(base)
        and d.repository_license_spdx == src.repository_license_spdx
        and d.repository_license_url == src.repository_license_url
        and d.extra.get("content_license_spdx") == src.repository_license_spdx
        and d.extra.get("rights_status") == RIGHTS_LICENSED
    )


def is_public_eligible(rec: StoredRecord) -> bool:
    return draft_is_public_eligible(rec.draft)


class ProfileViolation(RuntimeError):
    """The datastores do not satisfy the public profile (message is a short, generic code)."""

    log_safe = True


_KEYS_SQL = ", ".join(_lit(k) for k in sorted(ALLOWED_SOURCE_KEYS))

LOCKDOWN_SQL = f"""
CREATE TABLE IF NOT EXISTS {LOCK_TABLE} (
    profile    text PRIMARY KEY CHECK (profile = 'public'),
    locked_at  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE {LOCK_TABLE} ADD COLUMN IF NOT EXISTS policy_digest text;
ALTER TABLE {LOCK_TABLE} ADD COLUMN IF NOT EXISTS guard_digest text;
INSERT INTO {LOCK_TABLE} (profile) VALUES ('public') ON CONFLICT DO NOTHING;

-- Only genuine, rights-reviewed, provenance-consistent public documentation can be stored in
-- this database, whoever writes to it.
ALTER TABLE records DROP CONSTRAINT IF EXISTS records_public_profile_only;
ALTER TABLE records ADD CONSTRAINT records_public_profile_only CHECK ({ELIGIBLE_SQL});
ALTER TABLE sync_state DROP CONSTRAINT IF EXISTS sync_state_public_profile_only;
ALTER TABLE sync_state ADD CONSTRAINT sync_state_public_profile_only CHECK (
    corpus_id = 'public' AND source_type = 'doc_section' AND source_key IN ({_KEYS_SQL}));

CREATE OR REPLACE FUNCTION {GUARD_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'the public profile stores no tenants, principals, groups, sessions or audit'
        USING ERRCODE = 'check_violation';
END $$;
"""
for _t in TENANCY_TABLES:
    LOCKDOWN_SQL += (
        f"\nDROP TRIGGER IF EXISTS cf_public_forbid_{_t} ON {_t};\n"
        f"CREATE TRIGGER cf_public_forbid_{_t} BEFORE INSERT OR UPDATE ON {_t}\n"
        f"    FOR EACH STATEMENT EXECUTE FUNCTION {GUARD_FUNCTION}();\n"
    )
POLICY_DIGEST = hashlib.sha256(LOCKDOWN_SQL.encode()).hexdigest()


def _count(conn: Conn, sql: str, params: tuple[Any, ...] = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row["n"]) if row else -1  # -1 (never zero) if the query returned nothing


def _guard_state(conn: Conn) -> dict[str, Any]:
    cons = conn.execute(
        "SELECT c.conname, c.convalidated, c.conrelid::regclass::text AS rel,"
        " pg_get_constraintdef(c.oid) AS def FROM pg_constraint c"
        " WHERE c.conname = ANY(%s) ORDER BY c.conname, rel",
        (list(GUARD_CONSTRAINTS),),
    ).fetchall()
    trg = conn.execute(
        "SELECT t.tgname, t.tgenabled, t.tgrelid::regclass::text AS rel,"
        " pg_get_triggerdef(t.oid) AS def FROM pg_trigger t"
        " WHERE NOT t.tgisinternal AND t.tgname = ANY(%s) ORDER BY t.tgname, rel",
        (list(GUARD_TRIGGERS),),
    ).fetchall()
    fn = conn.execute(
        "SELECT prosrc FROM pg_proc WHERE proname = %s ORDER BY oid", (GUARD_FUNCTION,)
    ).fetchall()
    return {"constraints": cons, "triggers": trg, "functions": [r["prosrc"] for r in fn]}


def _guard_digest(state: dict[str, Any]) -> str:
    material = {
        "constraints": [[c["conname"], c["rel"], c["def"]] for c in state["constraints"]],
        "triggers": [[t["tgname"], t["rel"], t["def"]] for t in state["triggers"]],
        "functions": state["functions"],
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


def apply_lockdown(conn: Conn) -> None:
    """Idempotently lock a (migrated) database into the public profile, atomically. Refuses a
    database whose name is not ``*_public`` and one that already holds anything that is not
    eligible public documentation: the lock never silently adopts data."""
    with conn.transaction():
        row = conn.execute("SELECT current_database() AS db").fetchone()
        if row is None or not str(row["db"]).endswith("_public"):
            raise ProfileViolation("database_identity")
        for t in TENANCY_TABLES:
            if _count(conn, f"SELECT count(*) AS n FROM {t}"):
                raise ProfileViolation("tenancy_tables_not_empty")
        try:
            conn.execute(LOCKDOWN_SQL)
        except psycopg.errors.CheckViolation:
            raise ProfileViolation("existing_records_not_eligible") from None
        conn.execute(
            f"UPDATE {LOCK_TABLE} SET policy_digest = %s, guard_digest = %s"
            " WHERE profile = 'public'",
            (POLICY_DIGEST, _guard_digest(_guard_state(conn))),
        )


def verify_public_guard(conn: Conn) -> list[str]:
    """Structure only (cheap enough to run inside every verification snapshot): the lock, the
    database identity, the constraints, the triggers and the guard function are present, enabled,
    validated and unchanged since ``apply_lockdown`` recorded their digest."""
    present = conn.execute(
        "SELECT to_regclass(%s) IS NOT NULL AS present", (LOCK_TABLE,)
    ).fetchone()
    if present is None or not present["present"]:
        return ["no_profile_lock"]
    problems: list[str] = []
    db = conn.execute("SELECT current_database() AS db").fetchone()
    if db is None or not str(db["db"]).endswith("_public"):
        problems.append("database_identity")
    locks = conn.execute(f"SELECT * FROM {LOCK_TABLE}").fetchall()
    lock = locks[0] if len(locks) == 1 and locks[0]["profile"] == "public" else None
    if lock is None:
        problems.append("profile_lock_invalid")
    state = _guard_state(conn)
    found = {(c["conname"], c["rel"]) for c in state["constraints"]}
    if found != set(GUARD_CONSTRAINTS.items()) or not all(
        c["convalidated"] for c in state["constraints"]
    ):
        problems.append("constraint_missing")
    triggers = {(t["tgname"], t["rel"]) for t in state["triggers"]}
    if (
        triggers != set(GUARD_TRIGGERS.items())
        or any(t["tgenabled"] != "O" for t in state["triggers"])
        or len(state["functions"]) != 1
    ):
        problems.append("trigger_missing_or_disabled")
    if lock is not None:
        if lock.get("policy_digest") != POLICY_DIGEST:
            problems.append("policy_outdated")
        elif lock.get("guard_digest") != _guard_digest(state):
            problems.append("guard_changed")
    return problems


def verify_public_authority(conn: Conn) -> list[str]:
    """Physical checks of the authority: guards (``verify_public_guard``) plus the CONTENTS of
    every table. Returns short problem codes (empty means compliant)."""
    from contextforge.db.migrate import applied_versions, load_migrations

    problems = verify_public_guard(conn)
    if problems == ["no_profile_lock"]:
        return problems
    if {m.version for m in load_migrations()} != set(applied_versions(conn)):
        problems.append("schema_outdated")
    keys = sorted(ALLOWED_SOURCE_KEYS)
    if _count(conn, f"SELECT count(*) AS n FROM records WHERE NOT COALESCE(({BASE_SQL}), false)"):
        problems.append("ineligible_records")
    if _count(conn, "SELECT count(*) AS n FROM records WHERE source_key <> ALL(%s)", (keys,)):
        problems.append("source_not_allowlisted")
    if _count(conn, f"SELECT count(*) AS n FROM records WHERE NOT COALESCE(({RIGHTS_SQL}), false)"):
        problems.append("rights_not_reviewed")
    if _count(
        conn,
        f"SELECT count(*) AS n FROM records WHERE source_key = ANY(%s)"
        f" AND NOT COALESCE({PROVENANCE_SQL}, false)",
        (keys,),
    ):
        problems.append("provenance_inconsistent")
    if any(_count(conn, f"SELECT count(*) AS n FROM {t}") for t in TENANCY_TABLES):
        problems.append("tenancy_rows_present")
    if _count(
        conn,
        "SELECT count(*) AS n FROM sync_state WHERE source_key <> ALL(%s)"
        " OR corpus_id <> 'public' OR source_type <> 'doc_section'",
        (keys,),
    ):
        problems.append("sync_state_not_allowlisted")
    return problems


def _eligible_document_dsl() -> dict[str, Any]:
    """Elasticsearch/OpenSearch query matching a document that IS eligible public documentation.
    A missing field never matches a term, so a document lacking any required field is ineligible."""
    per_source = [
        {
            "bool": {
                "filter": [
                    {"term": {"source_key": s.source_key}},
                    {"term": {"repo": s.repo}},
                    {"term": {"commit": s.commit}},
                    {"term": {"repository_license_spdx": s.repository_license_spdx}},
                    {"term": {"content_license_spdx": s.repository_license_spdx}},
                ]
            }
        }
        for s in ALLOWED_GIT_DOC_SOURCES.values()
    ]
    return {
        "bool": {
            "filter": [
                {"term": {"corpus_id": "public"}},
                {"term": {"visibility": "public"}},
                {"term": {"access_model": "public"}},
                {"term": {"source_type": "doc_section"}},
                {"term": {"rights_status": RIGHTS_LICENSED}},
                {"bool": {"should": per_source, "minimum_should_match": 1}},
            ],
            "must_not": [{"exists": {"field": "acl_principals"}}],
        }
    }


def verify_public_index(client: Any, alias: str, *, expected_index: str | None = None) -> list[str]:
    """Physical checks of the serving index. The alias must resolve to exactly one index, carry no
    filter or routing (a filtered alias is a VIEW, not the index), and the PHYSICAL index must
    contain no document that is not eligible public documentation. Every shard must answer."""
    aliases = client.indices.get_alias(index=alias)
    targets = sorted(aliases)
    if len(targets) != 1:
        return ["alias_not_single_index"]
    physical = targets[0]
    meta = (aliases[physical].get("aliases") or {}).get(alias)
    if meta is None:
        return ["not_an_alias"]  # the configured name is a concrete index, not the serving alias
    problems: list[str] = []
    if set(meta) - {"is_write_index"}:
        problems.append("alias_filter_or_routing")
    if expected_index is not None and physical != expected_index:
        problems.append("unexpected_index")
    resp = client.count(
        index=physical, body={"query": {"bool": {"must_not": [_eligible_document_dsl()]}}}
    )
    shards = resp.get("_shards") or {}
    if (
        shards.get("failed")
        or not shards.get("total")
        or shards.get("successful") != shards.get("total")
    ):
        problems.append("index_shards_incomplete")
    if resp.get("count"):
        problems.append("ineligible_documents_in_index")
    return problems


def _reachable(clients: Sequence[Any]) -> list[tuple[Any, dict[str, Any]]]:
    out: list[tuple[Any, dict[str, Any]]] = []
    for c in clients:
        try:
            out.append((c, dict(c.info())))
        except Exception:
            log.debug("an OpenSearch endpoint did not answer the identity probe")
    return out


def verify_endpoints(
    clients: Sequence[Any], *, expected_cluster_name: str | None = None, require_all: bool = False
) -> list[str]:
    """Every configured endpoint is a different door to ONE cluster (same ``cluster_uuid``, and the
    expected name when one is configured). An endpoint that does not answer is skipped (node
    failover must keep working) but at least one must answer. Bootstrap can require every
    endpoint."""
    infos = [i for _, i in _reachable(clients)]
    if not infos:
        return ["no_reachable_endpoint"]
    if require_all and len(infos) != len(clients):
        return ["endpoint_unreachable"]
    uuids = {str(i.get("cluster_uuid", "")) for i in infos}
    problems: list[str] = []
    if len(uuids) > 1 or "" in uuids or "_na_" in uuids:
        problems.append("endpoint_cluster_mismatch")
    if expected_cluster_name is not None and {str(i.get("cluster_name")) for i in infos} != {
        expected_cluster_name
    }:
        problems.append("unexpected_cluster")
    return problems


def verify_public_serving(
    client: Any,
    alias: str,
    *,
    expected_index: str | None = None,
    endpoint_clients: Sequence[Any] = (),
    expected_cluster_name: str | None = None,
) -> list[str]:
    """Serving side only: endpoint/cluster identity and the physical index."""
    problems: list[str] = []
    if endpoint_clients:
        problems += verify_endpoints(endpoint_clients, expected_cluster_name=expected_cluster_name)
        for c, _ in _reachable(endpoint_clients):  # each reachable door shows the same target
            problems += verify_public_index(c, alias, expected_index=expected_index)
    else:
        if expected_cluster_name is not None:
            problems += verify_endpoints([client], expected_cluster_name=expected_cluster_name)
        problems += verify_public_index(client, alias, expected_index=expected_index)
    return problems


def verify_public_profile(conn: Conn, client: Any, alias: str, **serving: Any) -> list[str]:
    return sorted(
        {*verify_public_authority(conn), *verify_public_serving(client, alias, **serving)}
    )


def require_public_profile(conn: Conn, client: Any, alias: str, **kwargs: Any) -> None:
    problems = verify_public_profile(conn, client, alias, **kwargs)
    if problems:
        log.error("public profile violation", extra={"problems": sorted(set(problems))})
        raise ProfileViolation("public profile verification failed")


class BuildRefused(RuntimeError):
    """The copy into the public profile was refused (short, generic message)."""

    log_safe = True


def _server_identity(conn: Conn) -> tuple[str, str]:
    row = conn.execute("SELECT current_database() AS db").fetchone()
    db = str(row["db"]) if row else ""
    try:
        with conn.transaction():  # a savepoint: a refusal must not abort the caller's snapshot
            got = conn.execute(
                "SELECT system_identifier::text AS s FROM pg_control_system()"
            ).fetchone()
        return db, str(got["s"]) if got else ""
    except psycopg.Error:
        return db, ""


def build_public_from(src_dsn: str, tgt: Conn, *, allow_renumber: bool = False) -> dict[str, Any]:
    """Copy ELIGIBLE documentation records (and their allowlisted sync state) from a source
    database into a locked public-profile database, through the normal authoritative write path.

    Order matters and nothing is written until every refusal that can be known in advance has
    been made: (1) the TARGET must already satisfy the whole profile; (2) the source is read in ONE
    read-only ``REPEATABLE READ`` snapshot, must be a different server/database than the target,
    and must hold no allowlisted-source record that fails the eligibility predicate; (3) only
    eligible, rights-reviewed, version-1 active records are copied, inside ONE target transaction,
    which is rolled back unless the target verifies clean afterwards. Record IDs, content hashes,
    versions, provenance and licence fields are preserved exactly (the draft is re-applied, so the
    same deterministic ``record_id`` and ``content_hash`` result). No issue, sandbox, tenant,
    session or audit row can reach the target (and its constraints would refuse them).
    """
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    from contextforge.db.store import RecordStore, row_to_stored

    target_problems = verify_public_authority(tgt)
    if target_problems:
        log.error("public build refused: target", extra={"problems": sorted(set(target_problems))})
        raise BuildRefused("target does not satisfy the public profile")
    keys = sorted(ALLOWED_SOURCE_KEYS)
    src = psycopg.connect(src_dsn, row_factory=dict_row)
    try:
        src.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        src.read_only = True
        with src.transaction():
            if _server_identity(src) == _server_identity(tgt):
                raise BuildRefused("source and target are the same database")
            noncompliant = _count(
                src,
                f"SELECT count(*) AS n FROM records WHERE source_key = ANY(%s)"
                f" AND NOT {ELIGIBLE_SQL}",
                (keys,),
            )
            if noncompliant:
                raise BuildRefused("the source holds allowlisted records that are not eligible")
            rows = src.execute(
                f"SELECT * FROM records WHERE {ELIGIBLE_SQL} AND source_key = ANY(%s)"
                " ORDER BY source_id",
                (keys,),
            ).fetchall()
            states = src.execute(
                "SELECT * FROM sync_state WHERE corpus_id = 'public' AND source_type ="
                " 'doc_section' AND source_key = ANY(%s) ORDER BY source_key",
                (keys,),
            ).fetchall()
    finally:
        src.close()
    odd = [r for r in rows if r["version_seq"] != 1 or r["tombstoned"]]
    if odd and not allow_renumber:
        raise BuildRefused("source records are not version 1 and active; identities would change")
    drafts = [row_to_stored(r).draft for r in rows]
    if not all(draft_is_public_eligible(d) for d in drafts):
        raise BuildRefused("a source record failed the eligibility predicate")
    counts: dict[str, int] = {}
    with tgt.transaction():  # atomic: a refusal or failed invariant leaves the target untouched
        store = RecordStore(tgt)
        for d in drafts:
            res = store.apply(d)
            counts[res.outcome.value] = counts.get(res.outcome.value, 0) + 1
        for st in states:
            tgt.execute(
                "INSERT INTO sync_state (corpus_id, source_key, source_type, checkpoint,"
                " last_attempt_at, last_success_at, last_status, last_error, last_run, updated_at,"
                " revision) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),%s)"
                " ON CONFLICT (corpus_id, source_key) DO UPDATE SET checkpoint=EXCLUDED.checkpoint,"
                " last_attempt_at=EXCLUDED.last_attempt_at,"
                " last_success_at=EXCLUDED.last_success_at, last_status=EXCLUDED.last_status,"
                " last_error=EXCLUDED.last_error, last_run=EXCLUDED.last_run,"
                " revision=EXCLUDED.revision",
                (st["corpus_id"], st["source_key"], st["source_type"], Jsonb(st["checkpoint"]),
                 st["last_attempt_at"], st["last_success_at"], st["last_status"], st["last_error"],
                 Jsonb(st["last_run"]), st["revision"]),
            )  # fmt: skip
        post = verify_public_authority(tgt)
        if post:
            log.error("public build refused: post-check", extra={"problems": sorted(set(post))})
            raise BuildRefused("the target failed verification after the copy; nothing was kept")
    return {"source_records": len(rows), "applied": counts, "problems": []}
