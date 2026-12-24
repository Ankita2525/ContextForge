"""Independent closure regressions: cluster identity at single-endpoint and bootstrap boundaries."""

from types import SimpleNamespace
from typing import Any

import pytest

from contextforge import cli
from contextforge.profile import verify_public_serving
from contextforge.search import opensearch_backend
from tests.unit.test_phase6_fix import GOOD_SHARDS, FakeClient
from tests.unit.test_profile import cfg


@pytest.mark.parametrize("name, expected", [("intended", []), ("wrong", ["unexpected_cluster"])])
def test_single_endpoint_checks_configured_cluster(name: str, expected: list[str]) -> None:
    client = FakeClient(
        {"cfpub-records-v3": {"aliases": {"cfpub-records": {}}}},
        {"count": 0, "_shards": GOOD_SHARDS},
        {"cluster_name": name, "cluster_uuid": "one"},
    )
    assert (
        verify_public_serving(client, "cfpub-records", expected_cluster_name="intended") == expected
    )


class BootstrapStub:
    """Test-only endpoint, never talks to a service."""

    def __init__(self, uuid: str, *, present: bool = False, down: bool = False) -> None:
        self.uuid = uuid
        self.present = present
        self.down = down
        self.indices = self

    def info(self) -> dict[str, Any]:
        if self.down:
            raise ConnectionError("test endpoint unavailable")
        return {"cluster_name": "intended", "cluster_uuid": self.uuid}

    def exists(self, index: str) -> bool:
        return self.present

    def exists_alias(self, name: str) -> bool:
        return self.present


@pytest.mark.parametrize(
    "other, expected",
    [
        (BootstrapStub("one"), []),
        (BootstrapStub("two"), ["endpoint_cluster_mismatch"]),
        (BootstrapStub("one", present=True), ["bootstrap_target_not_empty"]),
        (BootstrapStub("one", down=True), ["endpoint_unreachable"]),
    ],
)
def test_bootstrap_checks_every_endpoint_before_allowing_create(
    monkeypatch: pytest.MonkeyPatch, other: BootstrapStub, expected: list[str]
) -> None:
    first = BootstrapStub("one")
    monkeypatch.setattr(
        cli,
        "_pinned_backend",
        lambda _: SimpleNamespace(
            client=first, index_name="cfpub-records-v3", alias="cfpub-records"
        ),
    )
    monkeypatch.setattr(opensearch_backend, "endpoint_clients", lambda _: [first, other])
    settings = cfg(
        opensearch_urls=["http://127.0.0.1:29200", "http://127.0.0.1:29201"],
        opensearch_cluster_name="intended",
    )
    assert cli._public_serving_problems(settings, bootstrap=True) == expected
