"""Score the browser BM25 engine's dev-split rankings with the project's own metrics.

Reads rankings produced by ``web/showcase/scripts/rank-queries.mjs`` (document IDs per query) and
the FROZEN dev queries/qrels (read-only), and reports nDCG@10 / Recall@10 / MRR@10 over the
answerable dev queries, a per-type breakdown and a paired comparison against the recorded
OpenSearch BM25 arm of ``eval/runs/dev-final`` (full 1,205-section corpus, English analyzer).

Only the DEV split is used: the held-out split is one-shot and is not touched by this phase.
Nothing here writes into ``eval/``.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from contextforge.evaluation.dataset import load_eval_set
from contextforge.evaluation.metrics import (
    judged_fraction,
    mean,
    mrr_at_k,
    ndcg_at_k,
    paired_bootstrap,
    recall_at_k,
)

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rankings", required=True)
    ap.add_argument("--manifest", required=True, help="artifact manifest.json (for provenance)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", required=True)
    args = ap.parse_args()

    ev = load_eval_set(ROOT / "eval")
    rankings = {
        r["query_id"]: r for r in map(json.loads, Path(args.rankings).read_text().splitlines())
    }
    recorded = {}
    for line in (ROOT / "eval/runs/dev-final/per_query.jsonl").read_text().splitlines():
        r = json.loads(line)
        if r["arm"] == "bm25":
            recorded[r["query_id"]] = r["metrics"]

    per = []
    for q in ev.queries:
        if q.split != "dev" or q.id not in rankings:
            continue
        qrels = ev.qrels(q.id)
        ranked = rankings[q.id]["ranked"]
        per.append(
            {
                "id": q.id,
                "type": q.type,
                "answerable": q.answerable,
                "ndcg": ndcg_at_k(ranked, qrels),
                "recall": recall_at_k(ranked, qrels),
                "mrr": mrr_at_k(ranked, qrels),
                "judged": judged_fraction(ranked, ev.judged(q.id)),
                "returned_sections": rankings[q.id]["total_sections"],
            }
        )
    ans = [p for p in per if p["ndcg"] is not None]
    by_type: dict[str, list[float]] = defaultdict(list)
    for p in ans:
        by_type[p["type"]].append(p["ndcg"])
    pair_ids = [
        p["id"] for p in ans if p["id"] in recorded and recorded[p["id"]].get("ndcg@10") is not None
    ]
    a = [recorded[i]["ndcg@10"] for i in pair_ids]
    by_id = {p["id"]: p for p in ans}
    b = [by_id[i]["ndcg"] for i in pair_ids]
    cmp_ = paired_bootstrap(a, b)
    manifest = json.loads(Path(args.manifest).read_text())
    result = {
        "label": args.label,
        "split": "dev",
        "artifact_version": manifest["version"],
        "artifact_fingerprint_sha256": manifest["fingerprint_sha256"],
        "engine": "browser BM25F (TypeScript), k1=1.2 b=0.75 title weight 2, fixed a priori, not tuned",
        "queries_total": len(per),
        "answerable_queries": len(ans),
        "no_answer_queries": len(per) - len(ans),
        "ndcg@10": round(mean([p["ndcg"] for p in ans]), 4),
        "recall@10": round(mean([p["recall"] for p in ans]), 4),
        "mrr@10": round(mean([p["mrr"] for p in ans]), 4),
        "judged@10_mean": round(mean([p["judged"] for p in ans]), 4),
        "judged_note": "judgments were pooled from the OpenSearch arms (judged@10 = 1.0 for them by "
        "construction). A new engine retrieves some unjudged documents that score as 0, so this "
        "comparison, if anything, favours the OpenSearch arm.",
        "ndcg@10_by_type": {
            t: {"n": len(v), "ndcg@10": round(mean(v), 4)} for t, v in sorted(by_type.items())
        },
        "vs_recorded_opensearch_bm25_dev_final": {
            "note": "same 31 answerable dev queries; OpenSearch arm = eval/runs/dev-final bm25 "
            "(full corpus, including the few sections this artifact withholds)",
            "n": cmp_.n,
            "opensearch_bm25_ndcg@10": round(cmp_.mean_a, 4),
            "browser_bm25_ndcg@10": round(cmp_.mean_b, 4),
            "mean_delta_browser_minus_opensearch": round(cmp_.mean_delta, 4),
            "ci95": [round(cmp_.ci_low, 4), round(cmp_.ci_high, 4)],
            "ci_excludes_zero": cmp_.ci_excludes_zero,
            "browser_wins_losses_ties": [cmp_.wins_b, cmp_.losses_b, cmp_.ties],
            "bootstrap": {"resamples": cmp_.resamples, "seed": cmp_.seed},
        },
    }
    Path(args.out).write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "ndcg@10_by_type"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
