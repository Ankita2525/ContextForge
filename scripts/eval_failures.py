#!/usr/bin/env python3
"""Per-query failure analysis for one evaluation run: `scripts/eval_failures.py <run-dir>`.

Reads only the run's per_query.jsonl and the frozen queries/qrels (IDs, ranks and grades; no
source text) and writes ``failures.md`` next to the summary. Pure standard library.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

THRESHOLD = 0.6  # a query is a "failure" for an arm below this nDCG@10


def short(doc: str) -> str:
    return doc.replace("doc:fastapi/fastapi:docs/en/docs/", "F:").replace(
        "doc:opensearch-project/documentation-website:", "O:"
    )


def main(run_dir: Path) -> None:
    root = run_dir.parent.parent
    queries = {q["id"]: q for q in map(json.loads, (root / "queries.jsonl").read_text().splitlines())}
    qrels: dict[str, dict[str, int]] = {}
    for line in (root / "qrels.jsonl").read_text().splitlines():
        r = json.loads(line)
        qrels.setdefault(r["query_id"], {})[r["doc_id"]] = r["grade"]
    rows: dict[tuple[str, str], dict] = {}
    for line in (run_dir / "per_query.jsonl").read_text().splitlines():
        r = json.loads(line)
        rows[(r["query_id"], r["arm"])] = r
    arms = sorted({a for _, a in rows})
    out = [f"# Failure analysis: {run_dir.name}", "",
           f"Queries with nDCG@10 < {THRESHOLD} for at least one arm. `rank` = position of the first "
           "relevant document (grade >= 1), `-` if none in the top 10.", ""]  # fmt: skip
    for qid in sorted({q for q, _ in rows}):
        q = queries[qid]
        if not q["answerable"]:
            continue
        nd = {a: rows[(qid, a)]["metrics"]["ndcg@10"] for a in arms}
        if all(v >= THRESHOLD for v in nd.values()):
            continue
        rel = {d: g for d, g in qrels[qid].items() if g > 0}
        first = {}
        for a in arms:
            ranked = rows[(qid, a)]["ranked"]
            first[a] = next((i + 1 for i, d in enumerate(ranked) if d in rel), "-")
        out.append(f"## {qid} [{q['type']}] {q['text']}")
        out.append("- nDCG@10: " + ", ".join(f"{a} {nd[a]:.2f}" for a in arms))
        out.append("- first relevant rank: " + ", ".join(f"{a} {first[a]}" for a in arms))
        out.append("- relevant: " + ", ".join(f"{short(d)}={g}" for d, g in sorted(rel.items())))
        for a in arms:
            top = rows[(qid, a)]["ranked"][:3]
            out.append(f"- {a} top3: " + ", ".join(short(d) + ("*" if d in rel else "") for d in top))
        out.append("")
    (run_dir / "failures.md").write_text("\n".join(out) + "\n")
    print(f"wrote {run_dir / 'failures.md'}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
