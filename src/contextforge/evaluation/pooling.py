"""Judgment pooling: the union of each arm's top-k documents, for annotators to grade.

Pooling from *every* arm (not just the one being promoted) is what keeps incomplete judgments
from systematically favouring one retriever. The pool carries source excerpts, so it is written
only to the git-ignored local data directory and is never committed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from contextforge.evaluation.dataset import EvalQuery
from contextforge.retrieval.service import RetrievalRequest, RetrievalService

POOL_ARMS = ("bm25", "vector", "hybrid", "bm25_ident")
TAG = re.compile(r"<[^>]+>")


@dataclass
class PoolEntry:
    doc_id: str
    title: str
    section: str | None
    snippet: str
    ranks: dict[str, int] = field(default_factory=dict)

    @property
    def best_rank(self) -> int:
        return min(self.ranks.values())


def pool_query(
    service: RetrievalService, q: EvalQuery, *, depth: int, rrf_k: int, k: int = 10,
    source_type: str = "doc_section",
) -> list[PoolEntry]:  # fmt: skip
    entries: dict[str, PoolEntry] = {}
    for arm in POOL_ARMS:
        res = service.retrieve(
            RetrievalRequest(
                text=q.text, mode=arm, unit="document", limit=k, depth=depth,  # type: ignore[arg-type]
                rrf_k=rrf_k, source_type=source_type,
            )
        )  # fmt: skip
        for r in res.hits:
            doc = r.hit.parent_id or r.hit.source_id
            e = entries.setdefault(
                doc,
                PoolEntry(doc, r.hit.title, r.hit.anchor, TAG.sub("", r.hit.snippet_html)[:150]),
            )
            e.ranks[arm] = r.rank
    return sorted(entries.values(), key=lambda e: (e.best_rank, e.doc_id))


def short(doc_id: str) -> str:
    return doc_id.replace("doc:fastapi/fastapi:docs/en/docs/", "F:").replace(
        "doc:opensearch-project/documentation-website:", "O:"
    )


def render_sheet(q: EvalQuery, pool: list[PoolEntry]) -> str:
    lines = [f"## {q.id} [{q.split}|{q.type}] {q.text}"]
    if q.authored_from:
        lines.append("   authored_from: " + ", ".join(short(d) for d in q.authored_from))
    for e in pool:
        ranks = " ".join(f"{a[:2]}{e.ranks[a]}" if a in e.ranks else f"{a[:2]}-" for a in POOL_ARMS)
        lines.append(f"  {short(e.doc_id)}  [{ranks}]  {e.title[:78]}")
    return "\n".join(lines)


def pool_to_json(pool: list[PoolEntry]) -> list[dict[str, Any]]:
    return [{"doc": e.doc_id, "ranks": e.ranks} for e in pool]
