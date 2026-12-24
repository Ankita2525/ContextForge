"""Phase 7: the bundle hygiene scanner catches planted violations; evidence equals its sources."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from contextforge.publication_evidence import build_evidence

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("phase7_bundle", ROOT / "scripts/phase7_bundle.py")
assert spec and spec.loader
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)

COMMIT = "1" * 40
URL = f"https://github.com/fastapi/fastapi/blob/{COMMIT}/docs/x.md"
NAMES = {
    "docs": "docs.aaaa.json",
    "index": "index.bbbb.json",
    "notices": "N.cccc.txt",
    "evidence": "evidence.dddd.json",
}
MANIFEST = {"files": {k: {"name": v} for k, v in NAMES.items()}}


def make(tmp: Path, **overrides: str) -> Path:
    """A minimal, CLEAN bundle directory (synthetic); overrides replace file contents."""
    (tmp / "data").mkdir(parents=True)
    (tmp / "assets").mkdir()
    files = {
        "index.html": '<script type="module" src="./assets/app.js"></script>',
        "assets/app.js": "console.log(1)",
        "assets/app.css": ".a{color:red}",
        f"data/{NAMES['docs']}": json.dumps(
            {"documents": [], "sections": [{"url": URL, "title": "T", "content": "Use the API."}]}
        ),
        f"data/{NAMES['index']}": json.dumps({"terms": {"api": [0, 1, 0]}}),
        f"data/{NAMES['evidence']}": json.dumps({"schema": "x"}),
        f"data/{NAMES['notices']}": "MIT License. See http://www.apache.org/licenses/ ",
    }
    files.update(overrides)
    for rel, text in files.items():
        (tmp / rel).write_text(text)
    return tmp


def test_a_clean_bundle_has_no_findings(tmp_path: Path) -> None:
    assert bundle.scan(make(tmp_path), MANIFEST) == []


@pytest.mark.parametrize(
    "rel, content, expect",
    [
        ("assets/app.js", 'fetch("http://127.0.0.1:8000/v1/search")', "unexpected URL"),
        ("assets/app.js", 'x="https://evil.example/collect"', "unexpected URL"),
        ("assets/app.js", 'const p="/Users/someone/project"', "/Users/"),
        ("assets/app.js", 'const k="CONTEXTFORGE_DATABASE_URL"', "CONTEXTFORGE_"),
        ("assets/app.js", "//# sourceMappingURL=app.js.map", "sourceMappingURL"),
        ("assets/app.js", 'const t="ghp_' + "a" * 24 + '"', "gh[pousr]"),
        ("index.html", "<p>sandbox tenant</p>", "sandbox"),
        ("data/N.cccc.txt", "contact zq-owner-marker@example.net", "owner identifier"),
        (
            "data/docs.aaaa.json",
            json.dumps(
                {
                    "documents": [],
                    "sections": [
                        {
                            "url": "https://github.com/evil/repo/blob/" + COMMIT + "/x.md",
                            "title": "t",
                            "content": "c",
                        }
                    ],
                }
            ),
            "allowlist",
        ),
        (
            "data/docs.aaaa.json",
            json.dumps(
                {
                    "documents": [],
                    "sections": [
                        {"url": URL, "title": "t", "content": "write to bob@private-corp.io"}
                    ],
                }
            ),
            "e-mail",
        ),
        (
            "data/docs.aaaa.json",
            json.dumps(
                {
                    "documents": [],
                    "sections": [{"url": URL, "title": "t", "content": "x", "record_id": "u"}],
                }
            ),
            "record_id",
        ),
        ("data/evidence.dddd.json", '{"queries":"qrels.jsonl"}', "qrels"),
        ("assets/image.png", "binary", "file type"),
    ],
)
def test_scanner_catches_planted_violation(
    tmp_path: Path, rel: str, content: str, expect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bundle, "owner_markers", lambda: ["zq-owner-marker"])  # an invented marker
    root = make(tmp_path)
    (root / rel).write_text(content)
    found = bundle.scan(root, MANIFEST)
    assert any(expect in p for p in found), found


def test_documentation_text_may_discuss_passwords_and_localhost(tmp_path: Path) -> None:
    doc = json.dumps(
        {
            "documents": [],
            "sections": [
                {
                    "url": URL,
                    "title": "t",
                    "content": "Run on localhost:8000 and hash the password; the /users/{id} path; mail user@example.com",
                }
            ],
        }
    )
    assert bundle.scan(make(tmp_path, **{f"data/{NAMES['docs']}": doc}), MANIFEST) == []


def test_vendor_markup_may_use_react_internal_urls_but_our_code_may_not(tmp_path: Path) -> None:
    ok = 'const n="http://www.w3.org/2000/svg",u="https://react.dev/errors/418";'
    assert bundle.scan(make(tmp_path, **{"assets/app.js": ok}), MANIFEST) == []


# ---- evidence generator: every figure equals the recorded artifact ---------------------------
def load(rel: str):  # type: ignore[no-untyped-def]
    return json.loads((ROOT / rel).read_text())


@pytest.fixture(scope="module")
def evidence():  # type: ignore[no-untyped-def]
    return build_evidence(ROOT)


def test_evidence_sources_are_hashed_and_exist(evidence) -> None:  # type: ignore[no-untyped-def]
    assert len(evidence["sources"]) == 8
    for rel, h in evidence["sources"].items():
        assert hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() == h


def test_evidence_frozen_evaluation_equals_the_recorded_runs(evidence) -> None:  # type: ignore[no-untyped-def]
    for split, run in (("dev", "dev-final"), ("heldout", "heldout-final")):
        s = load(f"eval/runs/{run}/summary.json")
        for arm in ("bm25", "vector", "hybrid"):
            for m in ("ndcg@10", "recall@10", "mrr@10"):
                assert evidence["frozen_evaluation"][split]["arms"][arm][m] == s["arms"][arm][m]
        p = s["paired"]["hybrid_vs_bm25"]["ndcg@10"]
        assert (
            evidence["frozen_evaluation"][split]["hybrid_vs_bm25_ndcg@10"]["delta"]
            == p["delta_b_minus_a"]
        )
        assert (
            evidence["frozen_evaluation"][split]["hybrid_vs_bm25_ndcg@10"]["ci_excludes_zero"]
            == p["ci_excludes_zero"]
        )


def test_evidence_heldout_hybrid_advantage_is_not_overstated(evidence) -> None:  # type: ignore[no-untyped-def]
    assert (
        evidence["frozen_evaluation"]["heldout"]["hybrid_vs_bm25_ndcg@10"]["ci_excludes_zero"]
        is False
    )


def test_evidence_load_numbers_equal_the_rev2_artifacts(evidence) -> None:  # type: ignore[no-untyped-def]
    for key, rel in (("single_node", "load-single-rev2"), ("three_node", "load-cluster-rev2")):
        doc = load(f"ops/measurements/phase6/{rel}.json")
        blk = evidence["distributed_experiments"]["load"][key]
        assert (
            blk["hybrid_c16"]["goodput_rps"] == doc["levels"]["hybrid@16"]["pooled"]["goodput_rps"]
        )
        assert (
            blk["hybrid_c16"]["p95_ms"]
            == doc["levels"]["hybrid@16"]["pooled"]["client_latency_success"]["p95_ms"]
        )
        assert blk["slo_passed"] == "13/13"
        for mode, pct in blk["overload_c32_refused_pct"].items():
            c = doc["levels"][f"{mode}@32"]["pooled"]
            assert pct == round(100 * c["status_breakdown"]["429"] / c["offered_requests"], 1)
    refused = [
        v
        for b in evidence["distributed_experiments"]["load"].values()
        for v in b["overload_c32_refused_pct"].values()
    ]
    assert (min(refused), max(refused)) == (68.8, 73.1)  # the corrected range Codex accepted


def test_evidence_fault_numbers_equal_the_rev2_artifacts(evidence) -> None:  # type: ignore[no-untyped-def]
    f = evidence["distributed_experiments"]["faults"]
    kill = load("ops/measurements/phase6/fault-node-primary-kill-rev2.json")["analysis"]
    assert (f["primary_node_sigkill"]["successes"], f["primary_node_sigkill"]["requests"]) == (
        kill["successes"],
        kill["requests"],
    )
    pg = load("ops/measurements/phase6/fault-pg-outage-rev2.json")["analysis"]
    assert f["authority_outage_10s"]["failed"] == pg["failures"] == 831
    assert f["authority_outage_10s"]["served_during_outage"] == 0


def test_evidence_contains_no_queries_judgments_or_document_text(evidence) -> None:  # type: ignore[no-untyped-def]
    flat = json.dumps(evidence)
    for needle in ("qrels", "query_id", '"text"', "doc:fastapi", "authored_from"):
        assert needle not in flat


def test_evidence_names_the_corpus_it_was_measured_on(evidence) -> None:  # type: ignore[no-untyped-def]
    rec = load("ops/measurements/phase7/browser-bm25-dev.json")
    assert (
        evidence["browser_engine"]["artifact_fingerprint_sha256"]
        == rec["artifact_fingerprint_sha256"]
    )
    assert "node_query_ms" not in rec  # timing noise must not enter a provenance-hashed file
    manifest = ROOT / "data/local/publication/bundle/data/manifest.json"
    if manifest.exists():  # the shipped corpus is the one the evaluation describes
        assert (
            json.loads(manifest.read_text())["fingerprint_sha256"]
            == rec["artifact_fingerprint_sha256"]
        )
