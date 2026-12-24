"""Command-line entry point: ``contextforge <command>``.

Network access to GitHub happens only for ``ingest github-issues --live``.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from contextforge.config import ConfigError, Settings, load_settings
from contextforge.logging_setup import configure_logging

log = logging.getLogger("contextforge.cli")


def _out(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str, ensure_ascii=False))


def _need_db(settings: Settings) -> str:
    if settings.database_url is None:
        raise ConfigError("CONTEXTFORGE_DATABASE_URL is required for this command")
    return settings.database_url.get_secret_value()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="contextforge", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    cfg = sub.add_parser("config", help="configuration utilities")
    cfg_sub = cfg.add_subparsers(dest="sub", required=True)
    cfg_sub.add_parser("check", help="validate configuration and print it with secrets masked")

    db = sub.add_parser("db", help="PostgreSQL schema")
    db_sub = db.add_subparsers(dest="sub", required=True)
    db_sub.add_parser("migrate", help="apply pending migrations")
    rb = db_sub.add_parser("rollback", help="DESTRUCTIVE: roll back the latest migration")
    rb.add_argument("--yes", action="store_true", help="confirm the rollback")

    ix = sub.add_parser("index", help="search index")
    ix_sub = ix.add_subparsers(dest="sub", required=True)
    ix_sub.add_parser(
        "create", help="create the versioned index + alias, or verify no mapping drift"
    )
    ix_sub.add_parser("check", help="read-only mapping drift check")
    pj = ix_sub.add_parser("sync", help="project records not yet indexed from PostgreSQL")
    pj.add_argument("--limit", type=int, default=1000)
    pj.add_argument(
        "--allow-missing-vectors",
        action="store_true",
        help="LEGACY manual path: index records without a vector (a partial semantic projection "
        "that `reconcile` reports as vector_mismatch; never used by the worker)",
    )
    rb_ = ix_sub.add_parser(
        "rebuild",
        help="build a NEW index generation from PostgreSQL, validate it, optionally publish it",
    )
    rb_.add_argument("--target-version", type=int, choices=[2, 3], default=3)
    rb_.add_argument(
        "--generation",
        type=int,
        default=1,
        help="physical index generation (>1 = repair rebuild into a new index of the same schema)",
    )
    rb_.add_argument("--publish", action="store_true", help="swap the alias if validation passes")
    rb_.add_argument(
        "--allow-missing-vectors", action="store_true", help="do not require full vector coverage"
    )
    va = ix_sub.add_parser("validate", help="read-only: compare a generation with PostgreSQL")
    va.add_argument("--target-version", type=int, choices=[2, 3], default=3)
    rl = ix_sub.add_parser("rollback", help="point the alias back at an older kept generation")
    rl.add_argument("--to-version", type=int, choices=[2, 3], required=True)
    rl.add_argument("--yes", action="store_true", help="confirm the alias swap")
    ix_sub.add_parser("status", help="read-only: alias targets, generations, coverage")

    md = sub.add_parser("model", help="local embedding model (pinned, opt-in download)")
    md_sub = md.add_subparsers(dest="sub", required=True)
    mf = md_sub.add_parser("fetch", help="verify (and with --download, fetch) the pinned model")
    mf.add_argument("--download", action="store_true", help="REQUIRED to contact huggingface.co")
    md_sub.add_parser("info", help="pinned model identity, license evidence and local state")

    em = sub.add_parser("embed", help="embed active records into the derived embedding cache")
    em_sub = em.add_subparsers(dest="sub", required=True)
    er = em_sub.add_parser("run", help="one bounded embedding pass (local CPU, no network)")
    er.add_argument("--max-records", type=int)
    em_sub.add_parser("status", help="embedding coverage for the pinned model")

    ing = sub.add_parser("ingest", help="source ingestion")
    ing_sub = ing.add_subparsers(dest="sub", required=True)
    gh = ing_sub.add_parser(
        "github-issues", help="bounded sync of allowlisted public GitHub issues"
    )
    gh.add_argument("--repo", action="append", help="allowlisted owner/name (default: configured)")
    gh.add_argument(
        "--live",
        action="store_true",
        help="REQUIRED to contact api.github.com (opt-in; unauthenticated unless a token is set)",
    )

    gd = ing_sub.add_parser(
        "git-docs", help="bounded ingest of pinned, license-reviewed documentation snapshots"
    )
    gd.add_argument("--repo", action="append", help="allowlisted owner/name (default: configured)")
    gd.add_argument(
        "--download",
        action="store_true",
        help="REQUIRED to fetch a missing snapshot from github.com (read-only git, no token)",
    )
    gd.add_argument("--dry-run", action="store_true", help="extract and report; write nothing")
    gd.add_argument(
        "--reconcile-deletions",
        action="store_true",
        help="tombstone records absent from a COMPLETE, strictly newer, verified snapshot",
    )
    gd.add_argument("--max-delete-fraction", type=float, default=0.25)
    gd.add_argument("--manifest-dir", type=Path, help="write one manifest JSON per source here")

    sub.add_parser("status", help="record counts and per-source sync status")

    se = sub.add_parser("search", help="query the real index (public scope)")
    se.add_argument("query")
    se.add_argument("--limit", type=int, default=5)
    se.add_argument("--repo")
    se.add_argument("--mode", choices=["bm25", "vector", "hybrid", "bm25_ident"], default="bm25")
    se.add_argument("--unit", choices=["section", "document"], default="section")
    se.add_argument("--source-type", choices=["github_issue", "doc_section"])
    se.add_argument("--allow-degraded", action="store_true")

    pf = sub.add_parser("profile", help="documentation-only PUBLIC candidate profile (local)")
    pf_sub = pf.add_subparsers(dest="sub", required=True)
    pf_sub.add_parser("init", help="migrate the public database and lock it into the profile")
    pb = pf_sub.add_parser("build", help="copy eligible documentation records from a dev database")
    pb.add_argument(
        "--source-env", required=True, help="NAME of the env var holding the SOURCE DSN"
    )
    pb.add_argument("--allow-renumber", action="store_true", help="accept source version_seq != 1")
    pf_sub.add_parser("verify", help="read-only: check authority and serving index physically")

    pu = sub.add_parser(
        "publication", help="publication candidate: eligible-section export and inventory (local)"
    )
    pu_sub = pu.add_subparsers(dest="sub", required=True)
    pe = pu_sub.add_parser("export", help="read-only: export publishable documentation sections")
    pe.add_argument("--out", required=True, help="directory to write (created; must be empty)")
    pv = pu_sub.add_parser("verify", help="re-check an export directory from its own contents")
    pv.add_argument("dir")

    sb = sub.add_parser(
        "sandbox", help="SYNTHETIC enterprise sandbox (opt-in; never touches the public corpus)"
    )
    sb_sub = sb.add_subparsers(dest="sub", required=True)
    sb_sub.add_parser("seed", help="seed synthetic tenants, personas and documents (idempotent)")
    sb_sub.add_parser("status", help="synthetic tenants, principals, group sizes, record counts")
    sb_sub.add_parser("matrix", help="the expected role matrix of the seed data (reference)")
    sc = sb_sub.add_parser("scenario", help="apply/recover a named before/after change")
    sc.add_argument("name", nargs="?")
    sc.add_argument("action", nargs="?", choices=["apply", "recover"])

    ses = sub.add_parser("session", help="DEMO-ONLY sessions for synthetic personas (operator)")
    ses_sub = ses.add_subparsers(dest="sub", required=True)
    si = ses_sub.add_parser("issue", help="issue a bearer token (shown once, never stored)")
    si.add_argument("--tenant", required=True)
    si.add_argument("--principal", required=True)
    si.add_argument("--ttl", type=int, default=3600, help="seconds, 60..86400")
    si.add_argument("--label")
    si.add_argument("--token-file", type=Path, help="write the token here (0600, no overwrite)")
    sr = ses_sub.add_parser("revoke", help="revoke one session")
    sr.add_argument("--session-id", required=True)
    sp = ses_sub.add_parser("revoke-principal", help="revoke every session of a principal")
    sp.add_argument("--tenant", required=True)
    sp.add_argument("--principal", required=True)
    sl = ses_sub.add_parser("list", help="sessions (never shows tokens or hashes)")
    sl.add_argument("--tenant")

    ac = sub.add_parser("access", help="synthetic-tenant group membership (operator)")
    ac_sub = ac.add_subparsers(dest="sub", required=True)
    for name_, hlp in (("member-add", "add to a group"), ("member-remove", "remove from a group")):
        a = ac_sub.add_parser(name_, help=hlp)
        a.add_argument("--tenant", required=True)
        a.add_argument("--group", required=True)
        a.add_argument("--principal", required=True)
    for name_, hlp in (
        ("principal-deactivate", "deactivate (sessions stop resolving)"),
        ("principal-activate", "re-activate"),
    ):
        a = ac_sub.add_parser(name_, help=hlp)
        a.add_argument("--tenant", required=True)
        a.add_argument("--principal", required=True)

    cx = sub.add_parser(
        "context",
        help="verified, token-budgeted evidence (same path as the API)",
        allow_abbrev=False,  # `--token` must not silently abbreviate `--token-env`
    )
    cx.add_argument("query")
    cx.add_argument("--scope", choices=["public", "sandbox"], default="public")
    cx.add_argument("--token-env", default="CONTEXTFORGE_DEMO_TOKEN", help="env var holding token")
    cx.add_argument("--mode", choices=["bm25", "vector", "hybrid"], default="hybrid")
    cx.add_argument("--max-items", type=int, default=5)
    cx.add_argument("--budget", type=int)
    cx.add_argument("--allow-degraded", action="store_true")

    wk = sub.add_parser("worker", help="durable indexing worker over the transactional outbox")
    wk_sub = wk.add_subparsers(dest="sub", required=True)
    for name, hlp in (
        ("run-once", "claim and process one batch per worker thread"),
        ("drain", "process until no event is due (events backing off stay queued)"),
        ("loop", "run until SIGINT/SIGTERM, then finish the current record and release claims"),
    ):
        w = wk_sub.add_parser(name, help=hlp)
        w.add_argument("--batch-size", type=int)
        w.add_argument("--concurrency", type=int)
    wk_sub.add_parser(
        "status", help="queue depth, ages, retries, dead letters, projection coverage"
    )

    ob = sub.add_parser(
        "outbox", help="outbox maintenance (explicit, bounded, never destructive to records)"
    )
    ob_sub = ob.add_subparsers(dest="sub", required=True)
    rq = ob_sub.add_parser("requeue", help="retry dead letters (attempt counter reset)")
    rq.add_argument("--limit", type=int, default=100)
    rq.add_argument("--reason", help="only dead letters with this terminal reason")
    pr = ob_sub.add_parser(
        "prune", help="delete finished (done/superseded) events older than N days"
    )
    pr.add_argument("--older-than-days", type=float, required=True)
    pr.add_argument("--limit", type=int, default=1000)
    bf = ob_sub.add_parser(
        "backfill", help="enqueue the CURRENT version of every record (idempotent)"
    )
    bf.add_argument("--all", action="store_true", required=True)

    rc = sub.add_parser(
        "reconcile", help="compare authority with the live index; repair what is safe"
    )
    rc.add_argument("--no-repair", action="store_true", help="report only")
    rc.add_argument("--limit", type=int, default=500, help="records per batch")
    rc.add_argument("--max-batches", type=int, help="stop after N batches (resume with --after)")
    rc.add_argument("--after", help="resume cursor printed as next_after")
    rc.add_argument("--verify", action="store_true", help="re-scan read-only after repair")

    ops = sub.add_parser("ops", help="local operational numbers (never exposed by the public API)")
    ops_sub = ops.add_subparsers(dest="sub", required=True)
    ops_sub.add_parser("status", help="queue, sync lag, projection coverage, topology")

    ev = sub.add_parser("eval", help="ranking evaluation (frozen queries, real index)")
    ev_sub = ev.add_subparsers(dest="sub", required=True)
    ep = ev_sub.add_parser("pool", help="write the judgment pool + sheet (local, git-ignored)")
    ep.add_argument("--split", choices=["dev", "heldout", "all"], default="all")
    ep.add_argument("--out", type=Path, default=Path("data/local/eval"))
    ev_sub.add_parser("freeze", help="write eval/FROZEN.json (queries, qrels, corpus, config)")
    ev_sub.add_parser("identity", help="read-only: fingerprint the live eligible corpus + index")
    fs = ev_sub.add_parser(
        "freeze-supplement",
        help="write a NEW dated eval/FROZEN.supplement-N.json (never overwrites a freeze)",
    )
    fs.add_argument("--note", required=True, help="why/when this identity was captured")
    cp = ev_sub.add_parser("compare", help="do two runs agree on every ranking and metric?")
    cp.add_argument("a")
    cp.add_argument("b")
    cp.add_argument("--runs-dir", type=Path, default=Path("eval/runs"))
    er_ = ev_sub.add_parser("run", help="run all arms on a split and write artifacts")
    er_.add_argument("--split", choices=["dev", "heldout"], required=True)
    er_.add_argument("--arms", default="bm25,vector,hybrid")
    er_.add_argument("--run-id")
    er_.add_argument(
        "--allow-shared-index",
        action="store_true",
        help="run although other corpora share the index (recorded as shared_index in the run)",
    )
    er_.add_argument("--rrf-k", type=int)
    er_.add_argument("--out", type=Path, default=Path("eval/runs"))

    sv = sub.add_parser("serve", help="run the API with uvicorn")
    sv.add_argument("--reload", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        return _dispatch(args, settings)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        from contextforge.logging_setup import redact_text

        print(f"error: {type(exc).__name__}: {redact_text(str(exc))[:300]}", file=sys.stderr)
        return 1


PUBLIC_REFUSED = {"sandbox", "session", "access"}
# Verified against the PHYSICAL authority before they run (they read or write the authority).
PUBLIC_AUTHORITY_CHECKED = {"outbox", "embed", "status", "publication"}
# ... and additionally against the serving index and endpoint identity (they read or write it).
PUBLIC_INDEX_CHECKED = {"worker", "index", "reconcile", "ops", "search", "context", "eval"}


def _public_serving_problems(settings: Settings, *, bootstrap: bool) -> list[str]:
    """Index/endpoint problems of the configured public serving target. ``bootstrap`` allows ONE
    thing: the designated alias and its index not existing yet (so ``index create`` can make them).
    A half-present target (index without alias, alias elsewhere) is never bootstrapped over."""
    from contextforge.profile import verify_endpoints, verify_public_serving
    from contextforge.search.opensearch_backend import endpoint_clients

    try:
        backend = _pinned_backend(settings)
        client = backend.client
        endpoints = endpoint_clients(settings) if len(settings.all_opensearch_urls()) > 1 else []
        if (
            bootstrap
            and not client.indices.exists(index=backend.index_name)
            and not client.indices.exists(index=backend.alias)
        ):
            # Creation is the only absent-index exception: all configured doors must
            # identify the same live cluster and agree that the target does not exist.
            candidates = endpoints or [client]
            problems = verify_endpoints(
                candidates, expected_cluster_name=settings.opensearch_cluster_name, require_all=True
            )
            if problems:
                return problems
            if any(
                c.indices.exists(index=backend.index_name) or c.indices.exists(index=backend.alias)
                for c in candidates
            ):
                return ["bootstrap_target_not_empty"]
            return []
        return verify_public_serving(
            client,
            settings.opensearch_alias,
            expected_index=backend.index_name,
            endpoint_clients=endpoints,
            expected_cluster_name=settings.opensearch_cluster_name,
        )
    except Exception:
        return ["index_unreachable_or_missing"]


def _public_guard(args: argparse.Namespace, settings: Settings) -> int | None:
    """On the public profile, refuse everything that could put non-documentation data in, and
    verify the physical profile (authority, and for index-touching commands the serving index and
    endpoint identity) before any command that reads or writes the datastores."""
    if settings.profile != "public":
        return None
    cmd = args.command
    refused = cmd in PUBLIC_REFUSED or (cmd == "ingest" and args.sub != "git-docs")
    refused = refused or (cmd == "db" and args.sub == "rollback")
    if refused:
        print("refused: not available on the public profile", file=sys.stderr)
        return 2
    index_checked = cmd in PUBLIC_INDEX_CHECKED
    if index_checked or cmd in PUBLIC_AUTHORITY_CHECKED or (cmd == "ingest"):
        from contextforge.db.store import connect
        from contextforge.profile import verify_public_authority

        try:
            with connect(_need_db(settings)) as conn:
                problems = verify_public_authority(conn)
        except Exception:
            problems = ["authority_unreachable"]
        if index_checked:
            problems += _public_serving_problems(
                settings, bootstrap=cmd == "index" and getattr(args, "sub", "") == "create"
            )
        if problems:
            print(f"refused: public profile check failed: {sorted(set(problems))}", file=sys.stderr)
            return 2
    return None


def _profile_cmd(args: argparse.Namespace, settings: Settings) -> int:
    import os

    from contextforge.config import effective_pg_destination
    from contextforge.db.migrate import migrate_up
    from contextforge.db.store import connect
    from contextforge.profile import ProfileViolation, apply_lockdown, verify_public_authority

    if settings.profile != "public":
        print(
            "refused: set CONTEXTFORGE_PROFILE=public (and the public datastores) first",
            file=sys.stderr,
        )
        return 2
    dsn = _need_db(settings)
    if args.sub == "init":
        with connect(dsn) as conn:
            _out({"migrations_applied": migrate_up(conn)})
            try:
                apply_lockdown(conn)
            except ProfileViolation as exc:
                print(f"refused: {exc}", file=sys.stderr)
                return 2
            problems = verify_public_authority(conn)
            _out({"locked": not problems, "problems": problems})
        return 0 if not problems else 1
    if args.sub == "verify":
        try:
            with connect(dsn) as conn:
                problems = verify_public_authority(conn)
        except Exception:
            problems = ["authority_unreachable"]
        problems += _public_serving_problems(settings, bootstrap=False)
        _out({"profile": "public", "compliant": not problems, "problems": sorted(set(problems))})
        return 0 if not problems else 1
    # build: READ-ONLY copy of eligible documentation records from a development database.
    src_dsn = os.environ.get(args.source_env)
    if not src_dsn:
        print(f"refused: {args.source_env} is not set", file=sys.stderr)
        return 2
    try:
        source = effective_pg_destination(src_dsn)
        target = effective_pg_destination(dsn)
    except ValueError:
        print(
            "refused: the source or target database URL is not a plain, explicit URI",
            file=sys.stderr,
        )
        return 2
    if source == target:
        print("refused: source and target are the same database", file=sys.stderr)
        return 2
    from contextforge.profile import BuildRefused, build_public_from

    with connect(dsn) as tgt:
        try:
            summary = build_public_from(src_dsn, tgt, allow_renumber=args.allow_renumber)
        except BuildRefused as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
    _out(summary)
    return 0 if not summary["problems"] else 1


def _publication_cmd(args: argparse.Namespace, settings: Settings) -> int:
    import hashlib
    from pathlib import Path

    from contextforge import publication as pub

    root = Path(__file__).resolve().parents[2]
    if args.sub == "verify":
        d = Path(args.dir)
        problems = pub.verify_export(json.loads((d / "records.json").read_text()))
        try:
            pub.verify_notice_blobs(root)
        except pub.PublicationError as exc:
            problems.append(str(exc))
        _out({"consistent": not problems, "problems": problems})
        return 0 if not problems else 1

    from contextforge.db.store import connect

    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        print("refused: the output directory is not empty", file=sys.stderr)
        return 2
    manifests = pub.load_manifests(root)
    with connect(_need_db(settings)) as conn:
        records = pub.read_documentation_records(conn)
    try:
        sel = pub.select_publishable(records)
        pub.verify_against_manifests(sel, manifests)
        export = pub.build_export(sel, source_snapshots=pub.source_snapshots(records))
        inventory = pub.build_inventory(sel, manifests)
        notices = pub.build_notices(root)
        problems = pub.verify_export(export)
    except pub.PublicationError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    if problems:
        print(f"refused: export inconsistent ({', '.join(problems)})", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "records.json": pub.canonical_json(export),
        "inventory.json": (json.dumps(inventory, indent=1, sort_keys=True) + "\n").encode(),
        "NOTICES.txt": notices.encode(),
    }
    for name, data in files.items():
        (out / name).write_bytes(data)
    summary = {
        "policy_version": pub.POLICY_VERSION,
        "fingerprint_sha256": export["fingerprint_sha256"],
        "counts": export["counts"],
        "inventory_counts": inventory["counts"],
        "files": {
            n: {"bytes": len(d), "sha256": hashlib.sha256(d).hexdigest()} for n, d in files.items()
        },
    }
    (out / "EXPORT.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    _out(summary)
    return 0


def _dispatch(args: argparse.Namespace, settings: Settings) -> int:
    cmd = args.command
    blocked = _public_guard(args, settings)
    if blocked is not None:
        return blocked
    if cmd == "profile":
        return _profile_cmd(args, settings)
    if cmd == "publication":
        return _publication_cmd(args, settings)
    if cmd == "config":
        _out(settings.redacted())
        return 0

    if cmd == "db":
        from contextforge.db.migrate import migrate_down_latest, migrate_up
        from contextforge.db.store import connect

        if args.sub == "rollback" and not args.yes:
            print("refusing to roll back without --yes", file=sys.stderr)
            return 2
        with connect(_need_db(settings)) as conn:
            if args.sub == "migrate":
                _out({"applied": migrate_up(conn)})
            else:
                _out({"rolled_back": migrate_down_latest(conn)})
        return 0

    if cmd == "index":
        return _index_cmd(args, settings)

    if cmd == "model":
        return _model_cmd(args, settings)

    if cmd == "embed":
        return _embed_cmd(args, settings)

    if cmd == "ingest" and args.sub == "git-docs":
        return _ingest_git_docs(args, settings)

    if cmd == "ingest":
        if not args.live:
            print(
                "refusing to contact GitHub without --live (live ingestion is opt-in). "
                "Fixture-based tests never need the network.",
                file=sys.stderr,
            )
            return 2
        from contextforge.db.store import RecordStore
        from contextforge.ingest import ingest_github_issues
        from contextforge.sources import get_github_source

        repos = [r.lower() for r in args.repo] if args.repo else settings.github_repos
        try:
            sources = [get_github_source(r) for r in repos]
        except ValueError as exc:  # non-allowlisted repository
            raise ConfigError(str(exc)) from None
        summaries = []
        with RecordStore.open(_need_db(settings)) as store:
            for src in sources:
                summaries.append(ingest_github_issues(settings, store, src).__dict__)
        _out(summaries)
        return 0 if all(s["status"] in {"ok", "partial"} for s in summaries) else 1

    if cmd == "status":
        from contextforge.db.store import RecordStore

        with RecordStore.open(_need_db(settings)) as store:
            _out(
                {
                    "records": store.counts(),
                    "sources": [s.__dict__ for s in store.list_sync_states()],
                }
            )
        return 0

    if cmd == "search":
        return _search_cmd(args, settings)

    if cmd == "worker":
        return _worker_cmd(args, settings)

    if cmd in ("sandbox", "session", "access"):
        return _access_cmd(args, settings)

    if cmd == "context":
        return _context_cmd(args, settings)

    if cmd == "outbox":
        return _outbox_cmd(args, settings)

    if cmd == "reconcile":
        return _reconcile_cmd(args, settings)

    if cmd == "ops":
        return _ops_cmd(settings)

    if cmd == "eval":
        return _eval_cmd(args, settings)

    if cmd == "serve":
        import uvicorn

        uvicorn.run(
            "contextforge.api.app:create_app",
            factory=True,
            host=settings.api_host,
            port=settings.api_port,
            reload=args.reload,
            log_config=None,
            access_log=False,  # the app emits its own structured, query-free request log
        )
        return 0

    return 2


def _pinned_backend(
    settings: Settings, version: int | None = None, generation: int | None = None
) -> Any:
    from contextforge.retrieval.runtime import MODEL_SPEC
    from contextforge.search.opensearch_backend import OpenSearchBackend

    update: dict[str, Any] = {}
    if version is not None:
        update["index_schema_version"] = version
    if generation is not None:
        update["index_generation"] = generation
    cfg = settings.model_copy(update=update) if update else settings
    return OpenSearchBackend.from_settings(cfg, model_key=MODEL_SPEC.key)


def _index_cmd(args: argparse.Namespace, settings: Settings) -> int:
    from contextforge.db.store import RecordStore
    from contextforge.search import lifecycle

    if args.sub in {"create", "check", "sync"}:
        backend = _pinned_backend(settings)
        if args.sub == "create":
            backend.ensure_index()
            _out({"index": backend.index_name, "alias": backend.alias, "mapping": "ok"})
        elif args.sub == "check":
            backend.check_index()
            _out({"index": backend.index_name, "alias": backend.alias, "mapping": "ok"})
        else:
            from contextforge.ingest import project_pending

            backend.check_index()
            with RecordStore.open(_need_db(settings)) as store:
                summary = project_pending(
                    store,
                    backend,
                    limit=args.limit,
                    allow_missing_vectors=args.allow_missing_vectors,
                )
            _out(summary.__dict__)
        return 0

    if args.sub == "status":
        backend = _pinned_backend(settings)
        client = backend.client
        out: dict[str, Any] = {
            "alias": backend.alias,
            "alias_targets": lifecycle.alias_targets(client, backend.alias),
        }
        gens = {}
        for name in sorted(client.indices.get(index=f"{backend.alias}-v*")):
            gens[name] = {"docs": client.count(index=name)["count"]}
        out["generations"] = gens
        with RecordStore.open(_need_db(settings)) as store:
            out["postgres"] = store.counts()
            out["embedding_coverage"] = store.embedding_coverage(backend.model_key)
        _out(out)
        return 0

    version = getattr(args, "target_version", None) or getattr(args, "to_version", None)
    backend = _pinned_backend(settings, version, getattr(args, "generation", None))
    with RecordStore.open(_need_db(settings)) as store:
        if args.sub == "rebuild":
            need_vec = backend.supports_vectors and not args.allow_missing_vectors
            r = lifecycle.build_validate_publish(
                store, backend, require_vectors=need_vec, publish=args.publish
            )
            rep = r["validation"]
            result: dict[str, Any] = {
                "attempt": r["attempt"],
                "build": r["build"],
                "validation": {**rep.__dict__, "ok": rep.ok},
                "published": r.get(
                    "published", "not requested or validation failed (alias unchanged)"
                ),
            }
            if "reconciled" in r:
                result["reconciled"] = r["reconciled"]
            _out(result)
            return 0 if rep.ok else 1
        if args.sub == "validate":
            rep = lifecycle.validate_generation(
                store, backend, require_vectors=backend.supports_vectors
            )
            _out({**rep.__dict__, "ok": rep.ok})
            return 0 if rep.ok else 1
        if args.sub == "rollback":
            if not args.yes:
                print("refusing to swap the alias without --yes", file=sys.stderr)
                return 2
            _out(lifecycle.rollback_generation(store, backend))
            return 0
    return 2


def _model_cmd(args: argparse.Namespace, settings: Settings) -> int:
    from contextforge.retrieval.embeddings import ModelUnavailable, model_path, verify_model_files
    from contextforge.retrieval.model_store import fetch_model
    from contextforge.retrieval.runtime import MODEL_SPEC as spec

    if args.sub == "fetch":
        target = fetch_model(spec, settings.model_dir, download=args.download)
        _out({"model_key": spec.key, "path": str(target), "verified": True})
        return 0
    state = "verified"
    try:
        verify_model_files(spec, model_path(settings.model_dir, spec))
    except ModelUnavailable as exc:
        state = f"not available: {exc}"
    _out(
        {
            "model_key": spec.key,
            "hf_repo": spec.hf_repo,
            "revision": spec.revision,
            "license": spec.license_spdx,
            "license_evidence": spec.license_evidence,
            "dimension": spec.dim,
            "max_tokens": spec.max_tokens,
            "query_prefix": spec.query_prefix,
            "pooling": spec.pooling,
            "files": [f.__dict__ for f in spec.files],
            "local_state": state,
        }
    )
    return 0


def _embed_cmd(args: argparse.Namespace, settings: Settings) -> int:
    from contextforge.db.store import RecordStore
    from contextforge.retrieval.pipeline import embed_pending
    from contextforge.retrieval.runtime import MODEL_SPEC, embedder_provider

    with RecordStore.open(_need_db(settings)) as store:
        if args.sub == "status":
            _out(
                {"model_key": MODEL_SPEC.key, "coverage": store.embedding_coverage(MODEL_SPEC.key)}
            )
            return 0
        embedder = embedder_provider(settings).get()
        summary = embed_pending(
            store, embedder, batch_size=settings.embedding_batch_size, max_records=args.max_records
        )
        _out({**summary.__dict__, "records_per_second": summary.records_per_second})
    return 0


def _verified_retriever(settings: Settings) -> Any:
    from contextforge.retrieval.online import VerifiedRetriever
    from contextforge.retrieval.runtime import embedder_provider
    from contextforge.retrieval.service import RetrievalService
    from contextforge.retrieval.verify import AuthorityGate

    gate = AuthorityGate(_need_db(settings), settings.verify_timeout_ms, profile=settings.profile)
    return VerifiedRetriever(
        RetrievalService(_pinned_backend(settings), embedder_provider(settings)), gate
    )


def _search_cmd(args: argparse.Namespace, settings: Settings) -> int:
    """Public-scope search through the SAME verified path as the API (no unverified route)."""
    from contextforge.retrieval.service import RetrievalRequest

    res = _verified_retriever(settings).search(
        RetrievalRequest(
            text=args.query,
            mode=args.mode,
            unit=args.unit,
            limit=min(args.limit, settings.max_result_limit),
            depth=settings.candidate_depth,
            rrf_k=settings.rrf_k,
            repo=args.repo.lower() if args.repo else None,
            source_type=args.source_type,
            allow_degraded=args.allow_degraded,
        ),
        "public",
        None,
    )
    _out(
        {
            "mode_requested": res.mode_requested,
            "mode_served": res.mode_served,
            "degraded": res.degraded.__dict__ if res.degraded else None,
            "unit": res.unit,
            "verified_at": res.verified_at,
            "has_more": res.has_more,
            "timings_ms": res.timings_ms,
            "hits": [
                {
                    "rank": h.rank,
                    "title": h.record.draft.title,
                    "source_url": h.record.draft.source_url,
                    "source_type": h.record.draft.source_type.value,
                    "lexical_rank": h.lexical_rank,
                    "lexical_score": h.lexical_score,
                    "vector_rank": h.vector_rank,
                    "vector_score": h.vector_score,
                    "fused_score": h.fused_score,
                    "source_updated_at": h.record.draft.source_updated_at,
                }
                for h in res.hits
            ],
        }
    )
    return 0


def _eval_cmd(args: argparse.Namespace, settings: Settings) -> int:
    from contextforge.evaluation.cli_impl import run_eval_command

    return run_eval_command(args, settings, _pinned_backend, _need_db, _out)


def _make_worker(settings: Settings, args: argparse.Namespace) -> Any:
    from contextforge.outbox import OutboxConfig
    from contextforge.retrieval.runtime import embedder_provider
    from contextforge.worker import IndexingWorker, WorkerConfig

    backend = _pinned_backend(settings)
    backend.check_index()  # fail closed if the alias/model/mapping is not what this process expects
    cfg = WorkerConfig(
        batch_size=getattr(args, "batch_size", None) or settings.worker_batch_size,
        concurrency=getattr(args, "concurrency", None) or settings.worker_concurrency,
        poll_interval_s=settings.worker_poll_interval_s,
        outbox=OutboxConfig(
            lease_seconds=settings.worker_lease_seconds,
            max_attempts=settings.worker_max_attempts,
            backoff_base_s=settings.worker_backoff_base_s,
            backoff_cap_s=settings.worker_backoff_cap_s,
        ),
    )
    return IndexingWorker(_need_db(settings), backend, embedder_provider(settings), cfg)


def _worker_cmd(args: argparse.Namespace, settings: Settings) -> int:
    import signal

    from contextforge.db.store import RecordStore
    from contextforge.outbox import Outbox

    if args.sub == "status":
        return _ops_cmd(settings)
    worker = _make_worker(settings, args)
    if args.sub == "loop":
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: worker.stop.set())  # graceful: finish record, release
        stats = worker.loop()
    elif args.sub == "drain":
        stats = worker.drain()
    else:
        stats = worker.run_once()
    with RecordStore.open(_need_db(settings)) as store:
        queue = Outbox(store.conn, "cli").stats()["queue"]
    _out({"worker": stats.as_dict(), "queue_after": queue})
    return 1 if queue.get("dead") else 0


def _outbox_cmd(args: argparse.Namespace, settings: Settings) -> int:
    from contextforge.db.store import RecordStore
    from contextforge.outbox import Outbox

    with RecordStore.open(_need_db(settings)) as store:
        ob = Outbox(store.conn, "cli")
        if args.sub == "requeue":
            _out({"requeued": ob.requeue_dead(args.limit, args.reason)})
        elif args.sub == "prune":
            _out({"pruned": ob.prune(args.older_than_days, args.limit)})
        else:  # backfill --all
            n = after = 0
            after_id = None
            while True:
                page = store.page_records(after_id, 500)
                if not page:
                    break
                after_id = page[-1].record_id
                for r in page:
                    n += 1
                    after += ob.enqueue(
                        r.record_id, r.draft.corpus_id, r.version_seq, "backfill",
                        "tombstone" if r.tombstoned else "upsert",
                    )  # fmt: skip
            _out({"records": n, "enqueued": after})
    return 0


def _reconcile_cmd(args: argparse.Namespace, settings: Settings) -> int:
    import uuid

    from contextforge.db.store import RecordStore
    from contextforge.reconcile import reconcile

    backend = _pinned_backend(settings)
    backend.check_index()
    with RecordStore.open(_need_db(settings)) as store:
        rep = reconcile(
            store,
            backend,
            limit=args.limit,
            max_batches=args.max_batches,
            repair=not args.no_repair,
            after=uuid.UUID(args.after) if args.after else None,
        )
        out = rep.as_dict()
        if args.verify and not args.no_repair:
            out["verify_after_repair"] = reconcile(store, backend, repair=False).as_dict()
    _out(out)
    return (
        0
        if rep.clean or (not args.no_repair and rep.requires_rebuild == 0 and rep.quarantined == 0)
        else 1
    )


def _ops_cmd(settings: Settings) -> int:
    from datetime import UTC, datetime

    from contextforge.db.store import RecordStore
    from contextforge.evaluation.corpus_identity import topology
    from contextforge.outbox import Outbox

    backend = _pinned_backend(settings)
    now = datetime.now(UTC)
    with RecordStore.open(_need_db(settings)) as store:
        stats = Outbox(store.conn, "cli").stats()
        sources = []
        for st in store.list_sync_states():
            since = (st.checkpoint or {}).get("since") or (st.checkpoint or {}).get("commit_time")
            sources.append(
                {
                    "source_key": st.source_key,
                    "last_status": st.last_status,
                    # how long ago the last COMPLETE run finished (a scheduler/sync lag)
                    "since_last_success_s": (now - st.last_success_at).total_seconds()
                    if st.last_success_at else None,
                    # age of the newest upstream change we have ingested. This is upstream
                    # activity, not our delay: a quiet upstream legitimately has a large value.
                    "newest_ingested_source_change_age_s": (
                        now - datetime.fromisoformat(since.replace("Z", "+00:00"))
                    ).total_seconds() if since else None,
                    "revision": st.revision,
                }
            )  # fmt: skip
    _out(
        {
            "outbox": stats,
            "sources": sources,
            "topology": topology(backend),
            "freshness_target_p95_s": settings.freshness_target_p95_s,
            "note": "freshness target is an unproven local target; see docs/PHASE_03_REPORT.md",
        }
    )
    return 0


def _ingest_git_docs(args: argparse.Namespace, settings: Settings) -> int:
    from contextforge.db.store import RecordStore
    from contextforge.ingest import ingest_git_docs
    from contextforge.sources import get_git_doc_source

    repos = [r.lower() for r in args.repo] if args.repo else settings.docs_repos
    try:
        sources = [get_git_doc_source(r) for r in repos]
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    out: list[dict[str, Any]] = []
    store_cm = None if args.dry_run else RecordStore.open(_need_db(settings))
    try:
        store = store_cm.__enter__() if store_cm else None
        for src in sources:
            summary = ingest_git_docs(
                store,
                src,
                settings.corpus_cache_dir,
                download=args.download,
                dry_run=args.dry_run,
                reconcile_deletions=args.reconcile_deletions,
                max_delete_fraction=args.max_delete_fraction,
            )
            if args.manifest_dir:
                args.manifest_dir.mkdir(parents=True, exist_ok=True)
                path = args.manifest_dir / f"{src.repo.replace('/', '__')}.manifest.json"
                path.write_text(json.dumps(summary.manifest, indent=2, sort_keys=True) + "\n")
            row = dict(summary.__dict__)
            row["manifest"] = (
                f"<{len(summary.manifest.get('documents', []))} documents; see --manifest-dir>"
            )
            out.append(row)
    finally:
        if store_cm:
            store_cm.__exit__(None, None, None)
    _out(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def _access_cmd(args: argparse.Namespace, settings: Settings) -> int:
    """Operator-only synthetic-sandbox, session and membership commands (local CLI, no HTTP)."""
    import os
    import uuid

    from contextforge.access.authority import AccessAuthority, AccessError
    from contextforge.db.store import RecordStore
    from contextforge.sandbox import catalog, scenarios, simulator

    with RecordStore.open(_need_db(settings)) as store:
        access = AccessAuthority(store.conn)
        try:
            if args.command == "sandbox":
                if args.sub == "seed":
                    _out({"seeded": simulator.seed(store, access), "synthetic": True})
                elif args.sub == "matrix":
                    _out(_role_matrix(catalog))
                elif args.sub == "scenario":
                    if not args.name:
                        _out({n: s.__dict__ for n, s in scenarios.SCENARIOS.items()})
                    else:
                        if args.action is None:
                            raise AccessError("give an action: apply or recover")
                        res = scenarios.run(args.name, args.action, store, access)
                        _out({"scenario": args.name, "action": args.action, **res.__dict__})
                else:  # status
                    rows = store.conn.execute(
                        "SELECT corpus_id, count(*) AS records,"
                        " count(*) FILTER (WHERE tombstoned) AS tombstoned,"
                        " count(*) FILTER (WHERE indexed_version_seq = version_seq) AS projected"
                        " FROM records WHERE corpus_id <> 'public' GROUP BY corpus_id"
                        " ORDER BY corpus_id"
                    ).fetchall()
                    _out({"sandbox_corpora": rows, "synthetic": True})
                return 0
            if args.command == "session":
                if args.sub == "issue":
                    issued = access.issue_session(
                        args.tenant, args.principal,
                        min(args.ttl, settings.sandbox_session_max_ttl_s), args.label,
                    )  # fmt: skip
                    meta = {
                        "session_id": str(issued.session_id),
                        "expires_at": issued.expires_at.isoformat(),
                        "token_written_to": str(args.token_file) if args.token_file else "stdout",
                    }
                    if args.token_file is not None:
                        fd = os.open(args.token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(fd, "w") as fh:
                            fh.write(issued.token + "\n")
                        _out(meta)
                    else:  # the token alone on stdout; everything else on stderr
                        print(issued.token)
                        print("# DEMO token (synthetic persona): shown once, not stored.",
                              file=sys.stderr)  # fmt: skip
                        print(json.dumps(meta), file=sys.stderr)
                elif args.sub == "revoke":
                    _out({"revoked": access.revoke_session(uuid.UUID(args.session_id))})
                elif args.sub == "revoke-principal":
                    _out({"revoked": access.revoke_principal_sessions(args.tenant, args.principal)})
                else:
                    _out(access.list_sessions(args.tenant))
                return 0
            # access
            if args.sub == "member-add":
                _out({"changed": access.add_member(args.tenant, args.group, args.principal)})
            elif args.sub == "member-remove":
                _out({"changed": access.remove_member(args.tenant, args.group, args.principal)})
            else:
                access.set_principal_active(
                    args.tenant, args.principal, args.sub == "principal-activate"
                )
                _out({"ok": True})
            return 0
        except AccessError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2


def _role_matrix(catalog: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"synthetic": True, "tenants": {}}
    for t in catalog.TENANTS:
        out["tenants"][t.tenant_id] = {
            "principals": {
                p: {
                    "role": t.personas.get(p, ""),
                    "can_read": [d.name for d in catalog.DOCS if catalog.can_read(d, t, p)],
                    "cannot_read": [
                        d.name
                        for d in catalog.DOCS
                        if d.tenant_id == t.tenant_id and not catalog.can_read(d, t, p)
                    ],
                }
                for p in t.principals
            }
        }  # fmt: skip
    return out


def _context_cmd(args: argparse.Namespace, settings: Settings) -> int:
    """The Context API's assembly, run locally (same verified path; token only via env var)."""
    import os
    import uuid

    from contextforge.access.tokens import well_formed
    from contextforge.api.views import context_response
    from contextforge.domain import clean_text
    from contextforge.retrieval.service import RetrievalRequest

    token = os.environ.get(args.token_env) if args.scope == "sandbox" else None
    if args.scope == "sandbox" and not well_formed(token):
        print(f"refused: set {args.token_env} to a demo token (never pass it as an argument)",
              file=sys.stderr)  # fmt: skip
        return 2
    text, _ = clean_text(args.query, settings.max_query_chars)
    if not text:
        print("refused: empty query", file=sys.stderr)
        return 2
    budget = min(args.budget or settings.context_default_budget_tokens,
                 settings.context_max_budget_tokens)  # fmt: skip
    items = max(1, min(args.max_items, settings.context_max_items))
    res = _verified_retriever(settings).search(
        RetrievalRequest(
            text=text, mode=args.mode, unit="document", limit=items, depth=settings.candidate_depth,
            rrf_k=settings.rrf_k, allow_degraded=args.allow_degraded,
        ),
        args.scope, token,
    )  # fmt: skip
    out = context_response(
        res, request_id=uuid.uuid4().hex, query=text, budget=budget, max_items=items,
        max_bytes=settings.context_max_response_bytes,
    )  # fmt: skip
    print(out.model_dump_json(indent=2))
    return 0
