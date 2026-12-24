"""Frozen query / judgment sets: loading, validation, fingerprints and the freeze gate.

Only queries, document IDs and grades are stored (license-safe): never source text. A
``FROZEN.json`` records the SHA-256 of the query and judgment files, the corpus fingerprints and
the retrieval configuration. Held-out metrics can only be produced when the files on disk still
match it, so a held-out number always refers to inputs fixed *before* it was computed.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

QUERY_TYPES = {
    "exact_identifier",
    "error_message",
    "paraphrase",
    "how_to",
    "cross_source",
    "no_answer",
}
SPLITS = {"dev", "heldout"}
GRADES = {0, 1, 2}


class DatasetError(ValueError):
    pass


@dataclass(frozen=True)
class EvalQuery:
    id: str
    split: str
    type: str
    text: str
    answerable: bool
    authored_from: tuple[str, ...]  # document IDs the author read to write the query


@dataclass(frozen=True)
class Judgment:
    query_id: str
    doc_id: str
    grade: int
    evidence: str  # anchors/section pointers that justify the grade (no source text)


@dataclass(frozen=True)
class EvalSet:
    queries: list[EvalQuery]
    judgments: list[Judgment]
    queries_sha256: str
    qrels_sha256: str

    def qrels(self, query_id: str) -> dict[str, int]:
        return {j.doc_id: j.grade for j in self.judgments if j.query_id == query_id}

    def judged(self, query_id: str) -> set[str]:
        return {j.doc_id for j in self.judgments if j.query_id == query_id}

    def split(self, name: str) -> list[EvalQuery]:
        return [q for q in self.queries if q.split == name]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            raise DatasetError(f"{path.name}:{n} is not valid JSON") from None
    return rows


def load_eval_set(
    directory: Path, known_docs: set[str] | None = None, *, require_judgments: bool = True
) -> EvalSet:
    qpath, jpath = directory / "queries.jsonl", directory / "qrels.jsonl"
    queries: list[EvalQuery] = []
    ids: set[str] = set()
    for r in _jsonl(qpath):
        q = EvalQuery(
            id=str(r["id"]),
            split=str(r["split"]),
            type=str(r["type"]),
            text=str(r["text"]),
            answerable=bool(r["answerable"]),
            authored_from=tuple(r.get("authored_from", [])),
        )
        if q.id in ids:
            raise DatasetError(f"duplicate query id {q.id}")
        if q.split not in SPLITS or q.type not in QUERY_TYPES or not q.text.strip():
            raise DatasetError(f"invalid query {q.id}")
        if len(q.text) > 256:
            raise DatasetError(f"query {q.id} exceeds the 256-character public limit")
        ids.add(q.id)
        queries.append(q)
    judgments: list[Judgment] = []
    seen: set[tuple[str, str]] = set()
    for r in _jsonl(jpath) if (jpath.is_file() or require_judgments) else []:
        j = Judgment(
            str(r["query_id"]), str(r["doc_id"]), int(r["grade"]), str(r.get("evidence", ""))
        )
        if j.query_id not in ids or j.grade not in GRADES or (j.query_id, j.doc_id) in seen:
            raise DatasetError(f"invalid or duplicate judgment {j.query_id}/{j.doc_id}")
        if known_docs is not None and j.doc_id not in known_docs:
            raise DatasetError(f"judgment for unknown document {j.doc_id}")
        seen.add((j.query_id, j.doc_id))
        judgments.append(j)
    by_q: dict[str, int] = {}
    for j in judgments:
        by_q[j.query_id] = by_q.get(j.query_id, 0) + (1 if j.grade > 0 else 0)
    for q in queries if require_judgments else []:
        if q.answerable and by_q.get(q.id, 0) == 0:
            raise DatasetError(f"answerable query {q.id} has no relevant judgment")
        if not q.answerable and by_q.get(q.id, 0) != 0:
            raise DatasetError(f"no-answer query {q.id} has a relevant judgment")
    return EvalSet(
        queries, judgments, sha256_file(qpath), sha256_file(jpath) if jpath.is_file() else ""
    )


def frozen_record(
    es: EvalSet, corpus_fingerprints: dict[str, str], config: dict[str, Any], model_key: str
) -> dict[str, Any]:
    return {
        "frozen": True,
        "queries_sha256": es.queries_sha256,
        "qrels_sha256": es.qrels_sha256,
        "corpus_fingerprints": corpus_fingerprints,
        "model_key": model_key,
        "config": config,
        "queries": {s: len(es.split(s)) for s in sorted(SPLITS)},
        "judgments": len(es.judgments),
        "note": "Written once, before held-out metrics. Any change to queries, judgments, "
        "corpus or config invalidates held-out results computed against an earlier freeze.",
    }


def check_frozen(
    directory: Path,
    es: EvalSet,
    corpus_fingerprints: dict[str, str],
    config: dict[str, Any],
    model_key: str,
) -> dict[str, Any]:
    """Return the freeze record, or raise if the inputs no longer match it."""
    path = directory / "FROZEN.json"
    if not path.is_file():
        raise DatasetError("eval/FROZEN.json is missing: run `contextforge eval freeze` first")
    rec: dict[str, Any] = json.loads(path.read_text())
    want = frozen_record(es, corpus_fingerprints, config, model_key)
    for key in ("queries_sha256", "qrels_sha256", "corpus_fingerprints", "model_key", "config"):
        if rec.get(key) != want[key]:
            raise DatasetError(f"frozen {key} no longer matches; held-out evaluation refused")
    return rec
