"""Public-profile configuration, routing and CLI guards (unit level; the physical checks against a
real PostgreSQL/OpenSearch are in tests/integration/test_public_profile.py)."""

from __future__ import annotations

import argparse
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from contextforge import cli
from contextforge.api.app import create_app
from contextforge.config import Settings
from contextforge.profile import ProfileViolation
from contextforge.search.mapping import index_body
from contextforge.search.opensearch_backend import OpenSearchBackend
from tests.fakes import FakeAuthority, InMemorySearchBackend
from tests.unit.test_api import hit

PUB_DB = "postgresql://cfx:s3cret-x@127.0.0.1:25432/cf_public"
DEV_DB = "postgresql://contextforge:s3cret-x@127.0.0.1:15432/contextforge"


def cfg(**over: Any) -> Settings:
    base: dict[str, Any] = {
        "profile": "public",
        "database_url": PUB_DB,
        "opensearch_url": "http://127.0.0.1:29200",
        "opensearch_alias": "cfpub-records",
    }
    base.update(over)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


# ---------------------------------------------------------------- configuration refuses cross-profile mixes
def test_a_correct_public_profile_loads() -> None:
    s = cfg()
    assert s.profile == "public" and s.all_opensearch_urls() == ["http://127.0.0.1:29200"]


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        (
            {"database_url": "postgresql://cfx:s3cret-x@127.0.0.1:25432/contextforge"},
            "must end with _public",
        ),
        ({"opensearch_alias": "contextforge-records"}, "must start with cfpub-"),
        (
            {"database_url": "postgresql://cfx:s3cret-x@127.0.0.1:15432/cf_public"},
            "development datastore ports",
        ),
        ({"opensearch_url": "http://127.0.0.1:9200"}, "development datastore ports"),
        (
            {
                "opensearch_url": "http://127.0.0.1:29200",
                "opensearch_urls": ["http://127.0.0.1:29201", "http://127.0.0.1:9200"],
            },
            "development datastore ports",
        ),
        ({"github_token": "ghp_" + "a" * 36}, "no GitHub credential"),
    ],
)
def test_public_profile_refuses_dev_datastores_and_credentials(
    over: dict[str, Any], needle: str
) -> None:
    with pytest.raises(ValueError, match=needle):
        cfg(**over)


def test_dev_profile_refuses_public_names() -> None:
    with pytest.raises(ValueError, match="dev profile"):
        Settings(_env_file=None, database_url=PUB_DB)  # type: ignore[arg-type,call-arg]
    with pytest.raises(ValueError, match="dev profile"):
        Settings(_env_file=None, opensearch_alias="cfpub-records")  # type: ignore[call-arg]
    assert Settings(_env_file=None, database_url=DEV_DB).profile == "dev"  # type: ignore[arg-type,call-arg]


def test_every_opensearch_url_is_validated_and_the_secret_database_url_is_never_printed() -> None:
    with pytest.raises(ValueError, match="plain http"):
        cfg(opensearch_urls=["http://127.0.0.1:29201", "http://10.0.0.7:29202"])
    red = json.dumps(cfg().redacted())
    assert "s3cret-x" not in red


# ---------------------------------------------------------------- index body and client wiring
def test_index_body_carries_shard_and_replica_settings() -> None:
    assert index_body()["settings"]["index"]["number_of_shards"] == 1
    assert index_body()["settings"]["index"]["number_of_replicas"] == 0
    b = index_body(3, "m", shards=3, replicas=2)
    assert (
        b["settings"]["index"]["number_of_shards"],
        b["settings"]["index"]["number_of_replicas"],
    ) == (3, 2)


def test_several_endpoints_become_a_retrying_multi_host_client() -> None:
    urls = ["http://127.0.0.1:29201", "http://127.0.0.1:29202", "http://127.0.0.1:29203"]
    b = OpenSearchBackend.from_settings(
        cfg(opensearch_url=urls[0], opensearch_urls=urls, index_replicas=2)
    )
    assert (b.shards, b.replicas) == (1, 2)
    pool = b.client.transport.connection_pool.connections  # type: ignore[attr-defined]
    assert sorted(c.host for c in pool) == sorted(urls)
    assert b.client.transport.max_retries == 2 and b.client.transport.retry_on_timeout is True  # type: ignore[attr-defined]
    single = OpenSearchBackend.from_settings(cfg())
    assert (
        single.client.transport.max_retries == 1
        and single.client.transport.retry_on_timeout is False
    )  # type: ignore[attr-defined]


# ---------------------------------------------------------------- API surface of the public profile
def public_app(problems: list[str] | None = None, **kw: Any) -> TestClient:
    backend = InMemorySearchBackend([hit(i) for i in range(1, 4)])
    app = create_app(
        cfg(), backend=backend, authority=FakeAuthority(), db_check=lambda: None,
        profile_check=lambda: list(problems or []), **kw,
    )  # fmt: skip
    return TestClient(app, raise_server_exceptions=False)


def test_the_public_profile_has_no_sandbox_routes_at_all() -> None:
    client = public_app()
    paths = set(client.get("/openapi.json").json()["paths"])
    assert paths == {
        "/healthz",
        "/readyz",
        "/v1/public/search",
        "/v1/public/sources",
        "/v1/public/context",
    }
    for p in ("/v1/sandbox/search", "/v1/sandbox/context"):
        assert client.get(p, params={"q": "x"}).status_code in (404, 405)
        assert client.post(p, json={"query": "x"}).status_code in (404, 405)
    # a sandbox-looking token changes nothing on the public routes
    assert (
        client.get(
            "/v1/public/search",
            params={"q": "x"},
            headers={"Authorization": "Bearer cfs_" + "a" * 43},
        ).status_code
        == 200
    )


def test_dev_profile_still_serves_the_sandbox_routes() -> None:
    app = create_app(
        Settings(_env_file=None),
        backend=InMemorySearchBackend(),
        authority=FakeAuthority(),
        db_check=lambda: None,
    )  # type: ignore[arg-type,call-arg]
    paths = set(TestClient(app).get("/openapi.json").json()["paths"])
    assert {"/v1/sandbox/search", "/v1/sandbox/context"} <= paths


def test_the_public_api_refuses_to_start_against_a_non_compliant_profile() -> None:
    with pytest.raises(ProfileViolation):
        create_app(
            cfg(),
            backend=InMemorySearchBackend(),
            authority=FakeAuthority(),
            profile_check=lambda: ["ineligible_records"],
        )
    with pytest.raises(ProfileViolation):  # no way to verify at all => closed, not open
        create_app(cfg(), backend=InMemorySearchBackend(), authority=FakeAuthority())


def test_public_readiness_is_generic_and_tracks_the_profile_check() -> None:
    good = public_app().get("/readyz")
    assert good.status_code == 200 and good.json()["checks"]["profile"] == {
        "ok": True,
        "detail": "public profile verified",
    }
    state = {"problems": []}  # type: ignore[var-annotated]
    backend = InMemorySearchBackend([hit(1)])
    app = create_app(
        cfg(),
        backend=backend,
        authority=FakeAuthority(),
        db_check=lambda: None,
        profile_check=lambda: list(state["problems"]),
    )
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/readyz").status_code == 200
    state["problems"] = ["ineligible_documents_in_index", "tenancy_rows_present"]
    bad = client.get("/readyz")
    assert bad.status_code == 503
    body = bad.text
    for leak in ("ineligible", "tenancy", "sandbox", "tenant", "acme", "postgresql", "s3cret"):
        assert leak not in body.lower()
    assert bad.json()["checks"]["profile"]["detail"] == "public profile check failing"


def test_public_sources_never_list_the_issue_source() -> None:
    client = public_app()
    r = client.get(
        "/v1/public/sources"
    )  # no database in the fake setup: fails closed, never lists issues
    assert r.status_code in (200, 503) and "github_issue" not in r.text


# ---------------------------------------------------------------- CLI guards
@pytest.mark.parametrize(
    "ns",
    [
        dict(command="sandbox", sub="seed"),
        dict(command="session", sub="issue"),
        dict(command="access", sub="member-add"),
        dict(command="ingest", sub="github-issues"),
        dict(command="db", sub="rollback"),
    ],
)
def test_public_profile_refuses_commands_that_could_admit_other_data(
    ns: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli._public_guard(argparse.Namespace(**ns), cfg()) == 2
    assert "not available on the public profile" in capsys.readouterr().err


def test_the_guard_is_inactive_on_the_dev_profile_and_for_harmless_commands() -> None:
    dev = Settings(_env_file=None)  # type: ignore[call-arg]
    for ns in (dict(command="sandbox", sub="seed"), dict(command="ingest", sub="github-issues")):
        assert cli._public_guard(argparse.Namespace(**ns), dev) is None
    assert cli._public_guard(argparse.Namespace(command="config", sub="check"), cfg()) is None
    assert cli._public_guard(argparse.Namespace(command="db", sub="migrate"), cfg()) is None
