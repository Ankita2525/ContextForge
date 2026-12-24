"""CLI implementation for ``contextforge eval ...`` (kept out of cli.py for readability)."""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from contextforge import __version__
from contextforge.config import Settings
from contextforge.db.store import RecordStore
from contextforge.evaluation import corpus_identity, dataset, pooling
from contextforge.evaluation.runner import EvalConfig, run_eval
from contextforge.retrieval.runtime import MODEL_SPEC, embedder_provider
from contextforge.retrieval.service import RetrievalService

EVAL_DIR = Path("eval")
FROZEN_ARMS = ("bm25", "vector", "hybrid")


def _corpus_state(
    settings: Settings, need_db: Callable[[Settings], str]
) -> tuple[dict[str, str], set[str]]:
    from contextforge.sources import ALLOWED_GIT_DOC_SOURCES

    fps: dict[str, str] = {}
    with RecordStore.open(need_db(settings)) as store:
        for src in ALLOWED_GIT_DOC_SOURCES.values():
            st = store.get_sync_state(src.corpus_id, src.source_key)
            fps[src.repo] = (st.checkpoint if st else {}).get("corpus_fingerprint_sha256", "")
        docs = {r.draft.extra["parent_id"] for r in _all_doc_records(store)}
    if not all(fps.values()):
        raise dataset.DatasetError("a documentation source has not been ingested")
    return fps, docs


def _all_doc_records(store: RecordStore) -> list[Any]:
    out: list[Any] = []
    after = None
    while True:
        page = store.page_records(after, 500)
        if not page:
            return out
        after = page[-1].record_id
        out.extend(
            r for r in page if r.draft.source_type.value == "doc_section" and not r.tombstoned
        )


def _meta(settings: Settings, backend: Any) -> dict[str, Any]:
    def run(cmd: list[str]) -> str:
        try:
            return subprocess.run(  # noqa: S603 - fixed argv (git/sysctl), read-only metadata
                cmd, capture_output=True, text=True, timeout=10, check=False
            ).stdout.strip()
        except Exception:
            return ""

    info = backend.client.info()
    return {
        "contextforge_version": __version__,
        "git_commit": run(["git", "rev-parse", "HEAD"]),
        "git_dirty": bool(run(["git", "status", "--porcelain"])),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu": run(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor(),
        "cpu_count": __import__("os").cpu_count(),
        "memory_bytes": int(run(["sysctl", "-n", "hw.memsize"]) or 0),
        "opensearch_version": info.get("version", {}).get("number"),
        "opensearch_topology": corpus_identity.topology(backend),  # read from the cluster
        "embedding_model": MODEL_SPEC.key,
        "embedding_threads": settings.embedding_threads,
        "index": backend.index_name,
        "index_schema_version": backend.schema_version,
    }


def run_eval_command(
    args: argparse.Namespace,
    settings: Settings,
    make_backend: Callable[..., Any],
    need_db: Callable[[Settings], str],
    out: Callable[[Any], None],
) -> int:
    if args.sub == "compare":
        return _compare_runs(args, out)
    backend = make_backend(settings)
    backend.check_index()
    provider = embedder_provider(settings)
    service = RetrievalService(backend, provider)
    fps, known_docs = _corpus_state(settings, need_db)
    es = dataset.load_eval_set(
        EVAL_DIR, known_docs=known_docs, require_judgments=args.sub != "pool"
    )

    if args.sub == "pool":
        outdir: Path = args.out
        outdir.mkdir(parents=True, exist_ok=True)
        queries = es.queries if args.split == "all" else es.split(args.split)
        sheet: list[str] = []
        pools: dict[str, Any] = {}
        for q in queries:
            pool = pooling.pool_query(
                service, q, depth=settings.candidate_depth, rrf_k=settings.rrf_k
            )
            pools[q.id] = pooling.pool_to_json(pool)
            sheet.append(pooling.render_sheet(q, pool))
        (outdir / "pool.json").write_text(json.dumps(pools))
        (outdir / "sheet.txt").write_text("\n\n".join(sheet) + "\n")
        out(
            {
                "queries": len(queries),
                "docs_to_judge": sum(len(p) for p in pools.values()),
                "out": str(outdir),
            }
        )
        return 0

    cfg = EvalConfig(depth=settings.candidate_depth, rrf_k=settings.rrf_k)
    if args.sub in {"identity", "freeze-supplement"}:
        with RecordStore.open(need_db(settings)) as store:
            ident = corpus_identity.compute_identity(store, backend, MODEL_SPEC.key)
        if args.sub == "identity":
            out(ident.as_dict())
            return 0
        n = 1 + max([_supp_number(p) for p in EVAL_DIR.glob("FROZEN.supplement-*.json")] or [0])
        path = EVAL_DIR / f"FROZEN.supplement-{n}.json"
        rec = corpus_identity.supplement_record(
            ident,
            dataset.sha256_file(EVAL_DIR / "FROZEN.json"),
            n,
            args.note,
        )
        path.write_text(
            json.dumps(rec, indent=2, sort_keys=True) + "\n"
        )  # never overwrites: n is new
        out({"written": str(path), **rec})
        return 0
    if args.sub == "freeze":
        rec = dataset.frozen_record(
            es, fps, cfg.as_dict() | {"arms": list(FROZEN_ARMS)}, MODEL_SPEC.key
        )
        (EVAL_DIR / "FROZEN.json").write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n")
        out(rec)
        return 0

    arms = tuple(a.strip() for a in args.arms.split(",") if a.strip())
    if args.rrf_k:
        cfg = EvalConfig(arms=arms, depth=cfg.depth, rrf_k=args.rrf_k)
    else:
        cfg = EvalConfig(arms=arms, depth=cfg.depth, rrf_k=cfg.rrf_k)
    frozen: dict[str, Any] | None = None
    if args.split == "heldout":
        frozen_cfg = cfg.as_dict() | {"arms": list(FROZEN_ARMS)}
        if set(arms) != set(FROZEN_ARMS):
            raise dataset.DatasetError("held-out runs must use exactly the frozen arms")
        frozen = dataset.check_frozen(EVAL_DIR, es, fps, frozen_cfg, MODEL_SPEC.key)
    t0 = __import__("time").perf_counter()
    embedder = provider.get()  # model load (cold start) is measured separately from query latency
    model_load_ms = round((__import__("time").perf_counter() - t0) * 1000, 1)
    supplement = _latest_supplement()
    # BM25 statistics (document counts, term frequencies) are shard-wide: documents in OTHER
    # corpora that share the index (e.g. the opt-in synthetic sandbox) shift scores slightly and
    # can reorder near-ties deep in a ranking even though every filter excludes them. The frozen
    # benchmark therefore refuses a shared index unless the caller says so; the reproducible
    # protocol is an isolated public-only index (see eval/README.md, scripts/eval_isolated.py).
    other_docs = backend.client.count(
        index=backend.index_name,
        body={"query": {"bool": {"must_not": [{"term": {"corpus_id": "public"}}]}}},
    )["count"]
    if args.split == "heldout" and other_docs and not args.allow_shared_index:
        raise dataset.DatasetError(
            f"the index also holds {other_docs} non-public documents; their statistics can "
            "reorder near-ties, so the frozen held-out run needs an isolated public-only index "
            "(scripts/eval_isolated.py) or an explicit --allow-shared-index (recorded in the run)"
        )
    with RecordStore.open(need_db(settings)) as store:
        # Refuses (CorpusDrift) if the live eligible corpus is inconsistent, differs from the
        # supplemental frozen identity, or changes while the evaluation runs.
        start = corpus_identity.compute_identity(store, backend, MODEL_SPEC.key)
        if supplement is not None:
            corpus_identity.require_matches(start, supplement)
        identity, result = corpus_identity.stable_identity(
            store, backend, MODEL_SPEC.key, lambda: run_eval(service, es, args.split, cfg)
        )
    if identity.comparable() != start.comparable():
        raise corpus_identity.CorpusDrift(
            ["the corpus changed between the start check and the run"]
        )
    run_id = args.run_id or f"{args.split}-{__import__('time').strftime('%Y%m%dT%H%M%S')}"
    outdir = args.out / run_id
    outdir.mkdir(parents=True, exist_ok=False)
    summary = {
        "run_id": run_id,
        "split": args.split,
        "config": cfg.as_dict(),
        "frozen": bool(frozen),
        "queries_sha256": es.queries_sha256,
        "qrels_sha256": es.qrels_sha256,
        "corpus_fingerprints": fps,
        "corpus_identity": identity.as_dict(),
        "supplemental_freeze": supplement["supplement"] if supplement else None,
        "environment": _meta(settings, backend),
        "model_load_ms_cold": model_load_ms,
        "embedder_dim": embedder.dim,
        "index_docs": backend.client.count(index=backend.index_name)["count"],
        "index_non_public_docs": other_docs,
        "shared_index": bool(other_docs),
        "latency": result.latency,
        **result.summary,
    }
    (outdir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    with (outdir / "per_query.jsonl").open("w") as fh:
        for r in result.per_query:
            fh.write(json.dumps({"query_id": r.query_id, "arm": r.arm, "ranked": r.ranked,
                                 "detail": r.ranks_detail, "metrics": r.metrics,
                                 "judged_at_10": r.judged_at_k}) + "\n")  # fmt: skip
    out({"run_id": run_id, "out": str(outdir), "arms": summary["arms"]})
    return 0


def _supp_number(path: Path) -> int:
    return int(path.stem.rsplit("-", 1)[1])


def _latest_supplement() -> dict[str, Any] | None:
    files = sorted(EVAL_DIR.glob("FROZEN.supplement-*.json"), key=_supp_number)
    if not files:
        return None
    rec: dict[str, Any] = json.loads(files[-1].read_text())
    if rec["original_freeze_sha256"] != dataset.sha256_file(EVAL_DIR / "FROZEN.json"):
        raise dataset.DatasetError("a supplemental freeze refers to a different original freeze")
    return rec


def _compare_runs(args: argparse.Namespace, out: Callable[[Any], None]) -> int:
    """Do two runs of the same split agree on every ranked list and every metric?"""

    def load(run: str) -> dict[tuple[str, str], dict[str, Any]]:
        rows = (args.runs_dir / run / "per_query.jsonl").read_text().splitlines()
        return {(r["query_id"], r["arm"]): r for r in map(json.loads, rows)}

    a, b = load(args.a), load(args.b)
    same_keys = a.keys() == b.keys()
    ranked = sum(1 for k in a if k in b and a[k]["ranked"] == b[k]["ranked"])
    metrics = sum(1 for k in a if k in b and a[k]["metrics"] == b[k]["metrics"])
    sa = json.loads((args.runs_dir / args.a / "summary.json").read_text())["arms"]
    sb = json.loads((args.runs_dir / args.b / "summary.json").read_text())["arms"]
    result = {
        "same_query_arm_pairs": same_keys,
        "pairs": len(a),
        "identical_rankings": ranked,
        "identical_metrics": metrics,
        "aggregates_equal": sa == sb,
    }
    out(result)
    return 0 if same_keys and ranked == len(a) and metrics == len(a) and sa == sb else 1
