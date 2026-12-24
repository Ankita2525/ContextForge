"""Run the frozen held-out evaluation against an ISOLATED, public-only copy of the index.

Why: BM25 statistics are shard-wide, so other corpora in the serving index (the opt-in synthetic
sandbox) can reorder near-ties deep in a ranking even though every filter excludes them. This
script mirrors exactly the genuine public records (and their cached embeddings) from PostgreSQL
into a separate alias on the same local cluster, runs ``contextforge eval run`` against that alias
through the normal corpus-identity gate, compares it with the original ``heldout-final`` run, and
deletes the mirror. It reads the authority and writes only the mirror index; the serving alias,
the database and the frozen files are never modified.

Usage: uv run python scripts/eval_isolated.py [--run-id ID] [--keep]
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

from opensearchpy import OpenSearch

from contextforge.config import load_settings
from contextforge.db.store import RecordStore
from contextforge.ingest import load_vector_payloads
from contextforge.retrieval.runtime import MODEL_SPEC
from contextforge.search.opensearch_backend import OpenSearchBackend

ALIAS = "cf-eval-profile"


def mirror_public(batch: int = 200) -> int:
    s = load_settings()
    assert s.database_url is not None
    client = OpenSearch(hosts=[s.opensearch_url], timeout=60)
    backend = OpenSearchBackend(client, ALIAS, model_key=MODEL_SPEC.key)
    for name in (f"{ALIAS}-v3", f"{ALIAS}-v2"):
        client.indices.delete(index=name, params={"ignore_unavailable": "true"})
    backend.ensure_index()
    n, after = 0, None
    with RecordStore.open(s.database_url.get_secret_value()) as store:
        while True:
            page = store.page_records(after, batch)
            if not page:
                break
            after = page[-1].record_id
            public = [r for r in page if r.draft.corpus_id == "public"]
            vectors, _ = load_vector_payloads(store, public, MODEL_SPEC.key)
            backend.index_records(public, vectors)
            n += len(public)
    backend.refresh()
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-id", default="heldout-phase4-isolated")
    ap.add_argument("--keep", action="store_true", help="keep the mirror index afterwards")
    args = ap.parse_args()
    n = mirror_public()
    print(f"mirrored {n} public records into alias {ALIAS!r}", file=sys.stderr)
    env = {**os.environ, "CONTEXTFORGE_OPENSEARCH_ALIAS": ALIAS}
    try:
        run = subprocess.run(  # noqa: S603 - fixed argv
            [sys.executable, "-m", "contextforge.cli", "eval", "run", "--split", "heldout",
             "--run-id", args.run_id],
            env=env, check=False,
        )  # fmt: skip
        if run.returncode:
            return run.returncode
        cmp = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "contextforge.cli", "eval", "compare", "heldout-final",
             args.run_id],
            env=env, check=False,
        )  # fmt: skip
        return cmp.returncode
    finally:
        if not args.keep:
            c = OpenSearch(hosts=[load_settings().opensearch_url], timeout=60)
            for name in (f"{ALIAS}-v3", f"{ALIAS}-v2"):
                c.indices.delete(index=name, params={"ignore_unavailable": "true"})


if __name__ == "__main__":
    raise SystemExit(main())
