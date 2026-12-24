"""Shared integration rig: PostgreSQL store + disposable OpenSearch index + worker factory."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from opensearchpy import OpenSearch

from contextforge.db.store import RecordStore
from contextforge.outbox import Outbox, OutboxConfig
from contextforge.retrieval.service import EmbedderProvider
from contextforge.search import lifecycle
from contextforge.search.backend import PublicSearchQuery
from contextforge.search.opensearch_backend import OpenSearchBackend
from contextforge.worker import IndexingWorker, WorkerConfig
from tests.fakes import FixtureEmbedder

PUB = "public"


def rid(store: RecordStore, n: int = 1) -> Any:
    r = store.get(PUB, f"doc_section:example/docs:docs/p{n}.md#a")
    assert r is not None
    return r.record_id


SID = "doc_section:example/docs:docs/p{n}.md#a"
FAST = OutboxConfig(lease_seconds=30, max_attempts=3, backoff_base_s=0.01, backoff_cap_s=0.05)
PATIENT = OutboxConfig(lease_seconds=30, max_attempts=10, backoff_base_s=0.01, backoff_cap_s=0.05)


@dataclass
class Rig:
    store: RecordStore
    backend: OpenSearchBackend
    dsn: str
    os_client: OpenSearch

    def worker(
        self, *, hooks: dict[str, Callable[[], None]] | None = None, provider: Any = "fixture",
        backend: OpenSearchBackend | None = None, batch: int = 10,
        outbox: OutboxConfig | None = None,
    ) -> IndexingWorker:  # fmt: skip
        prov = EmbedderProvider(lambda: FixtureEmbedder()) if provider == "fixture" else provider
        return IndexingWorker(
            self.dsn, backend or self.backend, prov,
            WorkerConfig(batch_size=batch, outbox=outbox or FAST, safety_margin_s=0.5), hooks=hooks,
        )  # fmt: skip

    def expire_leases(self) -> None:
        self.store.conn.execute(
            "UPDATE index_outbox SET lease_expires_at = now() - interval '1 second'"
            " WHERE status='leased'"
        )

    def make_due(self) -> None:
        self.store.conn.execute(
            "UPDATE index_outbox SET next_attempt_at = now() WHERE status='pending'"
        )

    def validate(self) -> lifecycle.ValidationReport:
        self.backend.refresh()
        return lifecycle.validate_generation(self.store, self.backend, require_vectors=True)

    def hits(self, text: str) -> list[str]:
        self.backend.refresh()
        page = self.backend.search_public(PublicSearchQuery(text=text, limit=20))
        return [h.source_id for h in page.hits]

    def doc(self, n: int) -> dict[str, Any]:
        r = rid(self.store, n)
        return self.os_client.get(index=self.backend.index_name, id=str(r))  # type: ignore[no-any-return]

    def statuses(self) -> dict[str, int]:
        return Outbox(self.store.conn, "t").stats()["queue"]  # type: ignore[no-any-return]
