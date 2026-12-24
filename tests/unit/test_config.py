from pathlib import Path

import pytest

from contextforge.config import ConfigError, Settings, load_settings


def make(**env: str) -> Settings:
    return Settings(_env_file=None, **env)  # type: ignore[arg-type]


def test_defaults_are_valid_and_loopback_only() -> None:
    s = make()
    assert s.opensearch_url == "http://127.0.0.1:9200"
    assert s.api_host == "127.0.0.1"
    assert s.github_token is None
    assert s.github_repos == ["fastapi/fastapi"]


def test_non_allowlisted_repo_is_rejected() -> None:
    with pytest.raises(ValueError, match="allowlist"):
        make(github_repos=["torvalds/linux"])  # type: ignore[arg-type]


def test_repo_names_are_normalized_and_deduplicated() -> None:
    assert make(github_repos=["FastAPI/FastAPI", "fastapi/fastapi"]).github_repos == [  # type: ignore[arg-type]
        "fastapi/fastapi"
    ]


def test_placeholder_database_password_is_rejected() -> None:
    with pytest.raises(ValueError, match="placeholder"):
        make(database_url="postgresql://u:change-me-local-only@127.0.0.1:5432/db")


def test_database_url_must_be_postgres_with_password() -> None:
    with pytest.raises(ValueError):
        make(database_url="mysql://u:p@127.0.0.1/db")
    with pytest.raises(ValueError):
        make(database_url="postgresql://u@127.0.0.1/db")


def test_plain_http_to_remote_opensearch_is_refused() -> None:
    with pytest.raises(ValueError, match="plain http"):
        make(opensearch_url="http://search.example.test:9200")
    assert make(opensearch_url="https://search.example.test:9200")


def test_credentials_over_remote_http_refused_even_with_override() -> None:
    with pytest.raises(ValueError, match="credentials"):
        make(
            opensearch_url="http://search.example.test:9200",
            allow_insecure_remote=True,  # type: ignore[arg-type]
            opensearch_username="u",
            opensearch_password="p",  # type: ignore[arg-type]
        )


def test_credentials_must_come_as_a_pair_and_not_in_url() -> None:
    with pytest.raises(ValueError, match="together"):
        make(opensearch_username="u")
    with pytest.raises(ValueError, match="embedded"):
        make(opensearch_url="http://user:pw@127.0.0.1:9200")


def test_api_host_must_be_loopback_by_default() -> None:
    with pytest.raises(ValueError, match="loopback"):
        make(api_host="0.0.0.0")  # noqa: S104


def test_github_api_must_be_https() -> None:
    with pytest.raises(ValueError, match="https"):
        make(github_api_base_url="http://api.github.com")


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_result_limit", 0),
        ("max_result_limit", 101),
        ("github_per_page", 101),
        ("github_max_issues_per_run", 0),
        ("opensearch_timeout_s", 0),
        ("log_level", "TRACE"),
        ("opensearch_alias", "Bad Alias"),
    ],
)
def test_bounds_are_enforced(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        make(**{field: value})


def test_limit_cannot_exceed_window() -> None:
    with pytest.raises(ValueError, match="window"):
        make(max_result_limit=50, max_result_window=10)


def test_secrets_never_appear_in_repr_or_redacted_dump() -> None:
    s = make(
        database_url="postgresql://u:s3cr3t-pw@127.0.0.1:5432/db",
        github_token="ghp_" + "a" * 36,  # type: ignore[arg-type]
        opensearch_username="u",
        opensearch_password="os-secret-pw",  # type: ignore[arg-type]
    )
    blob = repr(s) + str(s.redacted())
    for secret in ("s3cr3t-pw", "ghp_" + "a" * 36, "os-secret-pw"):
        assert secret not in blob
    assert s.redacted()["github_token"] == "<set>"


def test_load_settings_error_does_not_echo_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # no stray .env
    monkeypatch.setenv("CONTEXTFORGE_DATABASE_URL", "mysql://u:topsecretvalue@h/db")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "topsecretvalue" not in str(exc.value)
    assert "database_url" in str(exc.value)


def test_unprefixed_ambient_github_token_is_not_picked_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "b" * 36)
    assert load_settings().github_token is None


# ----------------------------------------------------------------------- Phase 2 settings
def test_phase2_defaults_are_bounded_and_consistent() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.index_schema_version == 3 and s.rrf_k == 60 and s.candidate_depth == 100
    assert s.candidate_depth >= s.max_result_window  # every page is backed by real candidates
    assert s.docs_repos == ["fastapi/fastapi", "opensearch-project/documentation-website"]
    assert str(s.model_dir) == "data/local/models" and str(s.corpus_cache_dir).startswith(
        "data/local/"
    )


@pytest.mark.parametrize(
    "env",
    [
        {"rrf_k": 0}, {"rrf_k": 1001}, {"candidate_depth": 9}, {"candidate_depth": 501},
        {"embedding_batch_size": 0}, {"embedding_batch_size": 65}, {"embedding_threads": 9},
        {"index_schema_version": 1}, {"index_schema_version": 4},
        {"candidate_depth": 50},  # smaller than max_result_window (100): pages would not be backed
        {"docs_repos": ["evil/repo"]}, {"docs_repos": ["fastapi/fastapi", "attacker/docs"]},
    ],
)  # fmt: skip
def test_phase2_settings_reject_unsafe_values(env: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValueError):
        Settings(_env_file=None, **env)  # type: ignore[call-arg]


def test_docs_repos_are_normalised_and_deduplicated() -> None:
    s = Settings(_env_file=None, docs_repos=["FastAPI/FastAPI", "fastapi/fastapi"])  # type: ignore[call-arg]
    assert s.docs_repos == ["fastapi/fastapi"]
