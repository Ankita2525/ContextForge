"""Frozen evaluation data: validation and the freeze gate. Fixtures are SYNTHETIC."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contextforge.evaluation.dataset import (
    DatasetError,
    check_frozen,
    frozen_record,
    load_eval_set,
)

Q = [
    {
        "id": "q1",
        "split": "dev",
        "type": "paraphrase",
        "text": "one",
        "answerable": True,
        "authored_from": ["doc:a"],
    },
    {
        "id": "q2",
        "split": "heldout",
        "type": "exact_identifier",
        "text": "two",
        "answerable": True,
        "authored_from": ["doc:b"],
    },
    {
        "id": "q3",
        "split": "dev",
        "type": "no_answer",
        "text": "nothing",
        "answerable": False,
        "authored_from": [],
    },
]
J = [
    {"query_id": "q1", "doc_id": "doc:a", "grade": 2, "basis": "x"},
    {"query_id": "q1", "doc_id": "doc:z", "grade": 0, "basis": "x"},
    {"query_id": "q2", "doc_id": "doc:b", "grade": 1, "basis": "x"},
    {"query_id": "q3", "doc_id": "doc:z", "grade": 0, "basis": "x"},
]


def write(d: Path, queries: list[dict], judgments: list[dict]) -> None:
    (d / "queries.jsonl").write_text("\n".join(json.dumps(q) for q in queries) + "\n")
    (d / "qrels.jsonl").write_text("\n".join(json.dumps(j) for j in judgments) + "\n")


def test_valid_set_loads_with_splits_and_graded_qrels(tmp_path: Path) -> None:
    write(tmp_path, Q, J)
    es = load_eval_set(tmp_path, known_docs={"doc:a", "doc:b", "doc:z"})
    assert [q.id for q in es.split("dev")] == ["q1", "q3"] and len(es.split("heldout")) == 1
    assert es.qrels("q1") == {"doc:a": 2, "doc:z": 0} and es.judged("q1") == {"doc:a", "doc:z"}
    assert len(es.queries_sha256) == 64 and len(es.qrels_sha256) == 64


@pytest.mark.parametrize(
    "mutate",
    [
        lambda q, j: ([*q, dict(q[0])], j),  # duplicate query id
        lambda q, j: ([{**q[0], "split": "test"}, *q[1:]], j),  # unknown split
        lambda q, j: ([{**q[0], "type": "weird"}, *q[1:]], j),  # unknown type
        lambda q, j: ([{**q[0], "text": "x" * 300}, *q[1:]], j),  # longer than the public limit
        lambda q, j: (q, [*j, {"query_id": "q9", "doc_id": "doc:a", "grade": 1}]),  # unknown query
        lambda q, j: (q, [*j, {"query_id": "q1", "doc_id": "doc:a", "grade": 1}]),  # duplicate pair
        lambda q, j: (q, [{**j[0], "grade": 3}, *j[1:]]),  # grade outside the scale
        lambda q, j: (q, j[2:]),  # answerable query without any relevant judgment
        lambda q, j: (
            q,
            [*j, {"query_id": "q3", "doc_id": "doc:a", "grade": 1}],
        ),  # no-answer marked relevant
    ],
)
def test_invalid_sets_are_rejected(tmp_path: Path, mutate) -> None:  # type: ignore[no-untyped-def]
    q, j = mutate([dict(x) for x in Q], [dict(x) for x in J])
    write(tmp_path, q, j)
    with pytest.raises(DatasetError):
        load_eval_set(tmp_path)


def test_judgments_for_documents_not_in_the_corpus_are_rejected(tmp_path: Path) -> None:
    write(tmp_path, Q, J)
    with pytest.raises(DatasetError, match="unknown document"):
        load_eval_set(tmp_path, known_docs={"doc:a"})


def test_freeze_gate_refuses_any_drift(tmp_path: Path) -> None:
    write(tmp_path, Q, J)
    es = load_eval_set(tmp_path)
    fps = {"r/a": "1" * 64}
    cfg = {"arms": ["bm25"], "rrf_k": 60}
    with pytest.raises(DatasetError, match="missing"):
        check_frozen(tmp_path, es, fps, cfg, "m@1")
    (tmp_path / "FROZEN.json").write_text(json.dumps(frozen_record(es, fps, cfg, "m@1")))
    assert check_frozen(tmp_path, es, fps, cfg, "m@1")["frozen"] is True
    for kwargs in (
        {"fingerprints": {"r/a": "2" * 64}},  # corpus changed
        {"config": {"arms": ["bm25"], "rrf_k": 61}},  # configuration changed
        {"model_key": "m@2"},  # embedding model changed
    ):
        with pytest.raises(DatasetError, match="no longer matches"):
            check_frozen(
                tmp_path,
                es,
                kwargs.get("fingerprints", fps),
                kwargs.get("config", cfg),
                kwargs.get("model_key", "m@1"),
            )
    write(tmp_path, Q, [*J[:-1], {**J[-1], "doc_id": "doc:changed"}])  # a judgment edited later
    with pytest.raises(DatasetError, match="no longer matches"):
        check_frozen(tmp_path, load_eval_set(tmp_path), fps, cfg, "m@1")


def test_the_committed_evaluation_set_is_valid_and_matches_its_freeze() -> None:
    root = Path(__file__).resolve().parents[2] / "eval"
    es = load_eval_set(root)
    frozen = json.loads((root / "FROZEN.json").read_text())
    assert (
        es.queries_sha256 == frozen["queries_sha256"] and es.qrels_sha256 == frozen["qrels_sha256"]
    )
    assert {q: len(es.split(q)) for q in ("dev", "heldout")} == frozen["queries"]
    assert 50 <= len(es.queries) <= 100
    assert sum(1 for q in es.queries if not q.answerable) >= 4
    assert all(len(q.text) <= 256 for q in es.queries)
