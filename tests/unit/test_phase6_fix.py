"""Phase 6 closure corrections (B1-B4), unit level. No network, no real credentials.

Stub OpenSearch clients below are explicitly labelled TEST FAKES; the physical behaviour against a
real PostgreSQL/OpenSearch is covered in tests/integration/test_phase6_fix.py.
"""

from __future__ import annotations

import argparse
from typing import Any

import pytest

from contextforge import cli
from contextforge.config import (
    Settings,
    canonical_http_url,
    effective_pg_destination,
)
from contextforge.domain import AccessModel, SourceType, Visibility
from contextforge.profile import (
    draft_is_public_eligible,
    verify_endpoints,
    verify_public_index,
)
from contextforge.sources import ALLOWED_GIT_DOC_SOURCES
from tests.helpers import make_doc_stored
from tests.unit.test_profile import PUB_DB, cfg

SECRET = "synthetic-secret-value"


# ---------------------------------------------------------------- B4: every URL, one validator
@pytest.mark.parametrize(
    "bad",
    [
        f"http://user:{SECRET}@127.0.0.1:29200",
        f"http://:{SECRET}@127.0.0.1:29200",
        "http://user@127.0.0.1:29200",
        "ftp://127.0.0.1:29200",
        "http://127.0.0.1:29200/prefix",
        "http://127.0.0.1:29200?x=1",
        "http://127.0.0.1:29200#frag",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:abc",
        " http://127.0.0.1:29200",
        "http://127.0.0.1:29200\n",
        "http://127.0.0.1 :29200",
        "http://",
        "",
        "http://host\\@127.0.0.1:29200",
    ],
)
def test_the_single_and_list_url_settings_share_one_strict_validator(bad: str) -> None:
    with pytest.raises(ValueError):
        canonical_http_url(bad)
    with pytest.raises(ValueError):
        cfg(opensearch_url=bad)
    with pytest.raises(ValueError):
        cfg(opensearch_urls=["http://127.0.0.1:29201", bad])


def test_a_validation_error_never_echoes_the_secret_it_rejected() -> None:
    for over in (
        {"opensearch_urls": [f"http://u:{SECRET}@127.0.0.1:29200"]},
        {"opensearch_url": f"http://u:{SECRET}@127.0.0.1:29200"},
        {"database_url": f"postgresql://cfx:{SECRET}@127.0.0.1:25432/cf_public?dbname=x"},
    ):
        with pytest.raises(ValueError) as exc:
            cfg(**over)
        assert SECRET not in str(exc.value) and SECRET not in repr(exc.value)


def test_legitimate_local_multi_node_configuration_still_loads_and_redacts_cleanly() -> None:
    urls = ["http://127.0.0.1:29201", "http://127.0.0.1:29202/", "http://localhost:29203"]
    s = cfg(opensearch_url=urls[0], opensearch_urls=urls, opensearch_cluster_name="cfx-cluster")
    assert s.all_opensearch_urls() == [
        "http://127.0.0.1:29201",
        "http://127.0.0.1:29202",
        "http://localhost:29203",
    ]
    dump = repr(s.redacted())
    assert SECRET not in dump and "s3cret-x" not in dump and "@" not in dump
    with pytest.raises(ValueError):  # duplicates are ambiguous
        cfg(opensearch_urls=[urls[0], urls[0]])
    with pytest.raises(ValueError):  # a primary URL that is not one of the list is contradictory
        cfg(opensearch_url="http://127.0.0.1:29209", opensearch_urls=urls)


# ---------------------------------------------------------------- B4: the EFFECTIVE libpq destination
@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://cfx:s3cret-x@127.0.0.1:25432/cf_public?dbname=contextforge&port=15432",
        "postgresql://cfx:s3cret-x@127.0.0.1:25432/cf_public?port=15432",
        "postgresql://cfx:s3cret-x@127.0.0.1:25432/cf_public?host=other.example",
        "postgresql://cfx:s3cret-x@127.0.0.1:25432/cf_public?hostaddr=10.0.0.9",
        "postgresql://cfx:s3cret-x@127.0.0.1:25432/cf_public?service=prod",
        "postgresql://cfx:s3cret-x@127.0.0.1:25432/cf_public?options=-csearch_path%3Dx",
        "postgresql://cfx:s3cret-x@127.0.0.1:25432,10.0.0.9:15432/cf_public",
        "postgresql://cfx:s3cret-x@127.0.0.1/cf_public",  # no explicit port (env default)
        "postgresql://cfx:s3cret-x@127.0.0.1:25432/",  # no explicit database
        "postgresql://cfx:s3cret-x@127.0.0.1:25432",
    ],
)
def test_the_public_profile_refuses_any_database_url_whose_destination_is_not_explicit(
    dsn: str,
) -> None:
    with pytest.raises(ValueError):
        cfg(database_url=dsn)


def test_the_effective_destination_is_what_libpq_parses_and_overrides_are_refused_everywhere() -> (
    None
):
    assert effective_pg_destination(PUB_DB) == ("127.0.0.1", 25432, "cf_public")
    ok = PUB_DB + "?connect_timeout=3&sslmode=disable&application_name=x"
    assert effective_pg_destination(ok) == ("127.0.0.1", 25432, "cf_public")
    # the dev profile applies the same parser: a dev URL cannot be redirected to a public database
    dev = "postgresql://contextforge:s3cret-x@127.0.0.1:15432/contextforge"
    with pytest.raises(ValueError):
        Settings(_env_file=None, database_url=dev + "?dbname=cf_public")  # type: ignore[arg-type,call-arg]
    with pytest.raises(ValueError):  # and a dev URL that LOOKS fine but is public underneath
        Settings(_env_file=None, database_url="postgresql://u:s3cret-x@127.0.0.1:15432/cf_public")  # type: ignore[arg-type,call-arg]


def test_environment_variables_that_redirect_libpq_are_refused_on_the_public_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg()  # fine without them
    for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        monkeypatch.setenv(name, "x")
        with pytest.raises(ValueError):
            cfg()
        monkeypatch.delenv(name)


# ---------------------------------------------------------------- B3: the eligibility predicate (mirror of the CHECK)
def _doc(repo: str = "fastapi/fastapi") -> Any:
    return make_doc_stored(1, "T", "synthetic text", repo=repo).draft


def test_the_eligibility_predicate_accepts_only_internally_consistent_allowlisted_records() -> None:
    for repo in ALLOWED_GIT_DOC_SOURCES:
        assert draft_is_public_eligible(_doc(repo))
    assert not draft_is_public_eligible(_doc("example/docs"))  # not allowlisted


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: {"source_key": "gitdocs:opensearch-project/documentation-website"},
        lambda d: {"source_url": d.source_url.replace("blob/", "blob/0")},
        lambda d: {"source_url": "https://example.com/" + d.source_url.split("//", 1)[1]},
        lambda d: {"source_id": d.source_id.replace("fastapi/fastapi", "someone/else")},
        lambda d: {"repository_license_spdx": "GPL-3.0"},
        lambda d: {"repository_license_url": "https://example.com/LICENSE"},
        lambda d: {"corpus_id": "acme-eng"},
        lambda d: {"visibility": Visibility.TENANT, "access_model": AccessModel.TENANT},
        lambda d: {"source_type": SourceType.GITHUB_ISSUE},
        lambda d: {"acl_principals": ("user:alice",)},
        lambda d: {"extra": {**d.extra, "rights_status": "local_only_unreviewed"}},
        lambda d: {"extra": {k: v for k, v in d.extra.items() if k != "rights_status"}},
        lambda d: {"extra": {**d.extra, "commit": "b" * 40}},
        lambda d: {"extra": {**d.extra, "repo": "someone/else"}},
        lambda d: {"extra": {**d.extra, "content_license_spdx": "GPL-3.0"}},
        lambda d: {"extra": {k: v for k, v in d.extra.items() if k != "commit"}},
    ],
)
def test_every_inconsistent_field_makes_a_record_ineligible(mutate: Any) -> None:
    d = _doc()
    try:
        bad = d.model_copy(update=mutate(d))
    except Exception:
        return  # the domain model itself already refuses this combination
    assert not draft_is_public_eligible(bad)


# ---------------------------------------------------------------- B1: index verification (TEST FAKE clients)
class FakeIndices:
    def __init__(self, aliases: dict[str, Any]) -> None:
        self._a = aliases

    def get_alias(self, index: str) -> dict[str, Any]:
        return self._a


class FakeClient:
    """TEST FAKE: returns a canned alias map and count response."""

    def __init__(self, aliases: dict[str, Any], count: dict[str, Any], info: Any = None) -> None:
        self.indices = FakeIndices(aliases)
        self._count = count
        self._info = info
        self.counted: list[str] = []

    def count(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self.counted.append(index)
        return self._count

    def info(self) -> dict[str, Any]:
        if isinstance(self._info, Exception):
            raise self._info
        return self._info or {}


GOOD_SHARDS = {"total": 1, "successful": 1, "failed": 0}


def fake(meta: dict[str, Any] | None = None, **count: Any) -> FakeClient:
    return FakeClient(
        {"cfpub-records-v3": {"aliases": {"cfpub-records": meta or {}}}},
        {"count": 0, "_shards": GOOD_SHARDS, **count},
    )


def test_the_physical_index_is_inspected_not_the_alias() -> None:
    c = fake()
    assert verify_public_index(c, "cfpub-records", expected_index="cfpub-records-v3") == []
    assert c.counted == ["cfpub-records-v3"]  # the PHYSICAL index, never the alias


@pytest.mark.parametrize(
    ("client", "expected"),
    [
        (fake({"filter": {"term": {"source_type": "doc_section"}}}), "alias_filter_or_routing"),
        (fake({"index_routing": "a"}), "alias_filter_or_routing"),
        (fake({"search_routing": "a"}), "alias_filter_or_routing"),
        (fake(count=7), "ineligible_documents_in_index"),
        (fake(_shards={"total": 2, "successful": 1, "failed": 1}), "index_shards_incomplete"),
        (fake(_shards={"total": 2, "successful": 1, "failed": 0}), "index_shards_incomplete"),
        (fake(_shards={}), "index_shards_incomplete"),
    ],
)
def test_filters_routing_ineligible_documents_and_partial_shards_are_all_rejected(
    client: FakeClient, expected: str
) -> None:
    assert expected in verify_public_index(client, "cfpub-records")


def test_the_alias_must_resolve_to_the_expected_physical_index() -> None:
    assert "unexpected_index" in verify_public_index(
        fake(), "cfpub-records", expected_index="cfpub-records-v9"
    )
    concrete = FakeClient({"cfpub-records": {"aliases": {}}}, {"count": 0, "_shards": GOOD_SHARDS})
    assert verify_public_index(concrete, "cfpub-records") == ["not_an_alias"]


def test_a_count_with_a_missing_shard_summary_does_not_pass() -> None:
    c = FakeClient(
        {"cfpub-records-v3": {"aliases": {"cfpub-records": {}}}}, {"count": 0}
    )  # no _shards at all
    assert "index_shards_incomplete" in verify_public_index(c, "cfpub-records")


def _node(uuid: str, name: str = "cfx-cluster") -> FakeClient:
    return FakeClient({}, {}, info={"cluster_uuid": uuid, "cluster_name": name})


def test_every_configured_endpoint_must_belong_to_the_same_cluster() -> None:
    assert verify_endpoints([_node("u1"), _node("u1"), _node("u1")]) == []
    assert "endpoint_cluster_mismatch" in verify_endpoints([_node("u1"), _node("u2")])
    assert "endpoint_cluster_mismatch" in verify_endpoints([_node("_na_")])
    assert verify_endpoints([_node("u1")], expected_cluster_name="cfx-cluster") == []
    assert "unexpected_cluster" in verify_endpoints(
        [_node("u1", "other")], expected_cluster_name="cfx-cluster"
    )


def test_a_down_endpoint_is_tolerated_for_failover_but_no_answer_at_all_is_not() -> None:
    down = FakeClient({}, {}, info=ConnectionError("down"))
    assert verify_endpoints([down, _node("u1"), _node("u1")]) == []
    assert verify_endpoints([down, down]) == ["no_reachable_endpoint"]
    assert "endpoint_cluster_mismatch" in verify_endpoints([down, _node("u1"), _node("u2")])


# ---------------------------------------------------------------- B3: CLI guards cover every datastore command
DEAD_DB = (
    "postgresql://cfx:s3cret-x@127.0.0.1:1/cf_public"  # nothing listens: authority unreachable
)


@pytest.mark.parametrize(
    "ns",
    [
        dict(command="worker", sub="run"),
        dict(command="outbox", sub="status"),
        dict(command="index", sub="sync"),
        dict(command="index", sub="create"),
        dict(command="reconcile", sub="run"),
        dict(command="embed", sub="run"),
        dict(command="status"),
        dict(command="search"),
        dict(command="context"),
        dict(command="eval", sub="identity"),
        dict(command="ingest", sub="git-docs"),
    ],
)
def test_every_command_that_reads_or_writes_a_datastore_is_blocked_when_the_authority_is_unverifiable(
    ns: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli._public_guard(argparse.Namespace(**ns), cfg(database_url=DEAD_DB)) == 2
    err = capsys.readouterr().err
    assert "public profile check failed" in err and "s3cret" not in err


def test_commands_that_touch_no_datastore_are_not_blocked() -> None:
    for ns in (dict(command="config", sub="check"), dict(command="model", sub="info")):
        assert cli._public_guard(argparse.Namespace(**ns), cfg(database_url=DEAD_DB)) is None
