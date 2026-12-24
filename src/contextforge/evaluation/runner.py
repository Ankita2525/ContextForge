"""Run every retrieval arm over the same queries and produce reproducible artifacts.

No source text is written to the artifacts: only document IDs, ranks, scores and timings.
"""

from __future__ import annotations

import random
import time
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from contextforge.evaluation.dataset import EvalQuery, EvalSet
from contextforge.evaluation.metrics import (
    judged_fraction,
    mean,
    mrr_at_k,
    ndcg_at_k,
    paired_bootstrap,
    percentile,
    recall_at_k,
)
from contextforge.retrieval.service import RetrievalRequest, RetrievalService

METRICS = ("ndcg@10", "recall@10", "mrr@10")
BOOTSTRAP_SEED = 20261222


@dataclass(frozen=True)
class EvalConfig:
    arms: tuple[str, ...] = ("bm25", "vector", "hybrid")
    k: int = 10
    depth: int = 100
    rrf_k: int = 60
    source_type: str = "doc_section"
    warmup_passes: int = 2
    repeats: int = 5
    bootstrap_resamples: int = 10_000

    def as_dict(self) -> dict[str, Any]:
        return {
            "arms": list(self.arms),
            "unit": "document",
            "k": self.k,
            "candidate_depth": self.depth,
            "rrf_k": self.rrf_k,
            "source_type_filter": self.source_type,
            "warmup_passes": self.warmup_passes,
            "repeats": self.repeats,
        }


@dataclass
class ArmQueryResult:
    query_id: str
    arm: str
    ranked: list[str]  # distinct document IDs, best first (top k)
    ranks_detail: list[dict[str, Any]]
    metrics: dict[str, float | None]
    judged_at_k: float


@dataclass
class EvalOutput:
    per_query: list[ArmQueryResult] = field(default_factory=list)
    latency: dict[str, dict[str, Any]] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)


def _request(q: EvalQuery, arm: str, cfg: EvalConfig) -> RetrievalRequest:
    return RetrievalRequest(
        text=q.text,
        mode=arm,  # type: ignore[arg-type]
        unit="document",
        limit=cfg.k,
        offset=0,
        depth=cfg.depth,
        rrf_k=cfg.rrf_k,
        source_type=cfg.source_type,
    )


def _score(ranked: Sequence[str], qrels: dict[str, int], k: int) -> dict[str, float | None]:
    return {
        "ndcg@10": ndcg_at_k(ranked, qrels, k),
        "recall@10": recall_at_k(ranked, qrels, k),
        "mrr@10": mrr_at_k(ranked, qrels, k),
    }


def run_eval(service: RetrievalService, es: EvalSet, split: str, cfg: EvalConfig) -> EvalOutput:
    queries = es.split(split)
    out = EvalOutput()
    # 1) relevance pass: one ranking per (arm, query); also the first warm-up for each arm
    for arm in cfg.arms:
        for q in queries:
            res = service.retrieve(_request(q, arm, cfg))
            if res.degraded is not None:
                raise RuntimeError(f"arm {arm} degraded during evaluation; refusing to continue")
            ranked = [r.hit.parent_id or r.hit.source_id for r in res.hits]
            detail = [
                {
                    "doc": r.hit.parent_id or r.hit.source_id,
                    "rank": r.rank,
                    "section": r.hit.anchor,
                    "lexical_rank": r.lexical_rank,
                    "vector_rank": r.vector_rank,
                    "fused_score": r.fused_score,
                    "score": r.fused_score
                    if r.fused_score is not None
                    else (r.vector_score if arm == "vector" else r.lexical_score),
                }
                for r in res.hits
            ]
            out.per_query.append(
                ArmQueryResult(
                    q.id,
                    arm,
                    ranked,
                    detail,
                    _score(ranked, es.qrels(q.id), cfg.k),
                    judged_fraction(ranked, es.judged(q.id), cfg.k),
                )
            )
    # 2) latency protocol. Warm-up passes are discarded. In the measured passes the arm order
    #    is shuffled per query with a fixed seed, so no arm systematically runs first/cold.
    rng = random.Random(BOOTSTRAP_SEED)  # noqa: S311 - seeded shuffle for a reproducible protocol
    for _ in range(cfg.warmup_passes):
        for q in queries:
            for arm in cfg.arms:
                service.retrieve(_request(q, arm, cfg))
    walls: dict[str, list[float]] = {a: [] for a in cfg.arms}
    totals: dict[str, list[float]] = {a: [] for a in cfg.arms}
    for _ in range(cfg.repeats):
        for q in queries:
            order = list(cfg.arms)
            rng.shuffle(order)
            for arm in order:
                t = time.perf_counter()
                res = service.retrieve(_request(q, arm, cfg))
                walls[arm].append((time.perf_counter() - t) * 1000)
                totals[arm].append(res.timings_ms["total"])
    for arm in cfg.arms:
        w, t_ = walls[arm], totals[arm]
        out.latency[arm] = {
            "n": len(w),
            "queries": len(queries),
            "repeats": cfg.repeats,
            "warmup_passes": cfg.warmup_passes + 1,
            "arm_order": "shuffled per query (seeded)",
            "wall_ms": {
                "p50": round(percentile(w, 50), 2),
                "p95": round(percentile(w, 95), 2),
                "mean": round(mean(w), 2),
            },
            "service_total_ms": {
                "p50": round(percentile(t_, 50), 2),
                "p95": round(percentile(t_, 95), 2),
            },
            "includes_query_embedding": arm in {"vector", "hybrid"},
        }
    out.summary = summarise(out, es, queries, cfg)
    return out


def summarise(
    out: EvalOutput, es: EvalSet, queries: Sequence[EvalQuery], cfg: EvalConfig
) -> dict[str, Any]:
    by_arm: dict[str, dict[str, ArmQueryResult]] = defaultdict(dict)
    for r in out.per_query:
        by_arm[r.arm][r.query_id] = r
    answerable = [q for q in queries if q.answerable]
    summary: dict[str, Any] = {
        "queries": len(queries),
        "answerable_queries": len(answerable),
        "no_answer_queries": len(queries) - len(answerable),
        "arms": {},
        "paired": {},
        "by_type": {},
        "no_answer_top1_scores": {},
    }
    for arm, rows in by_arm.items():
        arm_sum: dict[str, Any] = {}
        for m in METRICS:
            vals = [rows[q.id].metrics[m] for q in answerable]
            clean = [v for v in vals if v is not None]
            arm_sum[m] = round(mean(clean), 4)
        arm_sum["judged@10_mean"] = round(mean([rows[q.id].judged_at_k for q in answerable]), 4)
        summary["arms"][arm] = arm_sum
        types: dict[str, dict[str, Any]] = {}
        for t in sorted({q.type for q in answerable}):
            qs = [q for q in answerable if q.type == t]
            types[t] = {"n": len(qs)} | {
                m: round(mean([rows[q.id].metrics[m] or 0.0 for q in qs]), 4) for m in METRICS
            }
        summary["by_type"][arm] = types
    arms = list(by_arm)
    for i, a in enumerate(arms):
        for b in arms[i + 1 :]:
            comp: dict[str, Any] = {}
            for m in METRICS:
                x = [by_arm[a][q.id].metrics[m] or 0.0 for q in answerable]
                y = [by_arm[b][q.id].metrics[m] or 0.0 for q in answerable]
                pc = paired_bootstrap(x, y, resamples=cfg.bootstrap_resamples, seed=BOOTSTRAP_SEED)
                comp[m] = {
                    "delta_b_minus_a": round(pc.mean_delta, 4),
                    "ci95": [round(pc.ci_low, 4), round(pc.ci_high, 4)],
                    "ci_excludes_zero": pc.ci_excludes_zero,
                    "b_better": pc.wins_b, "b_worse": pc.losses_b, "ties": pc.ties,
                }  # fmt: skip
            summary["paired"][f"{b}_vs_{a}"] = comp
    for q in queries:
        if not q.answerable:
            summary["no_answer_top1_scores"][q.id] = {
                arm: (
                    by_arm[arm][q.id].ranks_detail[0]["score"]
                    if by_arm[arm][q.id].ranks_detail
                    else None
                )
                for arm in arms
            }
    return summary
