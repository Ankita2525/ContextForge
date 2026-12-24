"""Evidence summary for the public showcase, generated from recorded artifacts only.

Every number comes from a JSON artifact already in the repository (frozen evaluation runs, the
Phase 6 rev2 measurements, the Phase 7 browser-engine run); the generator copies and derives,
never estimates. Each source file's SHA-256 is recorded so a reader can tell exactly which
artifact a figure came from. Aggregates only: no queries, judgments, tokens or document text.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

SCHEMA = "contextforge.evidence/1"
_MODES = ("bm25", "vector", "hybrid", "context")


def _load(root: Path, rel: str, sources: dict[str, str]) -> Any:
    data = (root / rel).read_bytes()
    sources[rel] = hashlib.sha256(data).hexdigest()
    return json.loads(data)


def _arms(summary: dict[str, Any]) -> dict[str, dict[str, float]]:
    return {
        arm: {m: float(v[m]) for m in ("ndcg@10", "recall@10", "mrr@10")}
        for arm, v in sorted(summary["arms"].items())
    }


def _eval_block(summary: dict[str, Any]) -> dict[str, Any]:
    p = summary["paired"]["hybrid_vs_bm25"]["ndcg@10"]
    return {
        "split": summary["split"],
        "answerable_queries": summary["answerable_queries"],
        "arms": _arms(summary),
        "hybrid_vs_bm25_ndcg@10": {
            "delta": p["delta_b_minus_a"],
            "ci95": p["ci95"],
            "ci_excludes_zero": p["ci_excludes_zero"],
        },
    }


def _load_cell(doc: dict[str, Any], mode: str, level: int) -> dict[str, Any]:
    pooled = doc["levels"][f"{mode}@{level}"]["pooled"]
    lat = pooled["client_latency_success"]
    return {
        "requests": pooled["offered_requests"],
        "goodput_rps": pooled["goodput_rps"],
        "p95_ms": lat.get("p95_ms"),
        "failures": pooled["failures"],
        "status_breakdown": pooled["status_breakdown"],
    }


def _load_block(doc: dict[str, Any]) -> dict[str, Any]:
    refusal = {}
    for mode in _MODES:
        c = _load_cell(doc, mode, 32)
        refusal[mode] = round(100 * c["status_breakdown"].get("429", 0) / c["requests"], 1)
        if set(c["status_breakdown"]) - {"200", "429"}:
            raise ValueError("unexpected status in the overload cell")
    return {
        "label": doc["label"],
        "slo_passed": f"{sum(1 for s in doc['slo'] if s['pass'])}/{len(doc['slo'])}",
        "hybrid_c16": _load_cell(doc, "hybrid", 16),
        "bm25_c16": _load_cell(doc, "bm25", 16),
        "overload_c32_refused_pct": refusal,
        "nodes": doc["engine"]["cluster"]["number_of_nodes"],
    }


def build_evidence(root: Path) -> dict[str, Any]:
    src: dict[str, str] = {}
    dev = _load(root, "eval/runs/dev-final/summary.json", src)
    held = _load(root, "eval/runs/heldout-final/summary.json", src)
    browser = _load(root, "ops/measurements/phase7/browser-bm25-dev.json", src)
    single = _load(root, "ops/measurements/phase6/load-single-rev2.json", src)
    cluster = _load(root, "ops/measurements/phase6/load-cluster-rev2.json", src)
    kill = _load(root, "ops/measurements/phase6/fault-node-primary-kill-rev2.json", src)
    stop = _load(root, "ops/measurements/phase6/fault-node-primary-stop-rev2.json", src)
    pg = _load(root, "ops/measurements/phase6/fault-pg-outage-rev2.json", src)
    vs = browser["vs_recorded_opensearch_bm25_dev_final"]
    return {
        "schema": SCHEMA,
        "sources": dict(sorted(src.items())),
        "browser_engine": {
            "split": browser["split"],
            "artifact_fingerprint_sha256": browser["artifact_fingerprint_sha256"],
            "answerable_queries": browser["answerable_queries"],
            "ndcg@10": browser["ndcg@10"],
            "recall@10": browser["recall@10"],
            "mrr@10": browser["mrr@10"],
            "judged@10": browser["judged@10_mean"],
            "opensearch_bm25_ndcg@10": vs["opensearch_bm25_ndcg@10"],
            "delta_vs_opensearch_bm25": vs["mean_delta_browser_minus_opensearch"],
            "ci95": vs["ci95"],
            "ci_excludes_zero": vs["ci_excludes_zero"],
        },
        "frozen_evaluation": {"dev": _eval_block(dev), "heldout": _eval_block(held)},
        "distributed_experiments": {
            "environment": (
                f"{single['hardware']['cpu']}, {single['hardware']['cpus']} CPUs; every container, "
                "the API and the load generator on ONE machine"
            ),
            "load": {"single_node": _load_block(single), "three_node": _load_block(cluster)},
            "faults": {
                "primary_node_sigkill": {
                    "successes": kill["analysis"]["successes"],
                    "requests": kill["analysis"]["requests"],
                    "longest_success_gap_s": kill["analysis"]["longest_success_gap_s"],
                    "green_after_restart_s": kill["analysis"]["green_after_restart_s"],
                },
                "primary_node_graceful_stop": {
                    "successes": stop["analysis"]["successes"],
                    "requests": stop["analysis"]["requests"],
                    "longest_success_gap_s": stop["analysis"]["longest_success_gap_s"],
                    "green_after_restart_s": stop["analysis"]["green_after_restart_s"],
                },
                "authority_outage_10s": {
                    "requests": pg["analysis"]["requests"],
                    "failed": pg["analysis"]["failures"],
                    "failure_classes": pg["analysis"]["failure_classes"],
                    "served_during_outage": pg["analysis"]["latency_success_ms_by_phase"][
                        "during_outage"
                    ]["n"],
                },
            },
        },
    }
