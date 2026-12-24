"""Typed, validated configuration. All values come from the environment / local .env.

Secrets are ``SecretStr`` so they never appear in ``repr``, logs or ``config check``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Self
from urllib.parse import parse_qsl, unquote, urlsplit

import psycopg.conninfo
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from contextforge.sources import ALLOWED_GIT_DOC_SOURCES, ALLOWED_GITHUB_ISSUE_SOURCES

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEV_POSTGRES_PORT = 15432  # compose.yaml (development stack)
DEV_OPENSEARCH_PORT = 9200
PLACEHOLDER_SECRET = "change-me-local-only"  # noqa: S105 - documented placeholder, not a secret
# libpq URI query parameters that cannot move the connection destination or change its trust.
SAFE_PG_QUERY_KEYS = frozenset({"connect_timeout", "sslmode", "application_name"})
# Environment variables that libpq applies EVEN WHEN host/port/dbname are explicit in the URI.
PG_REDIRECTING_ENV = ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")


class ConfigError(ValueError):
    """Raised for invalid configuration; messages never include secret values."""


def canonical_http_url(v: str, *, allow_path: bool = False) -> str:
    """The one validator for every http(s) endpoint: a clean ``scheme://host[:port]`` with no
    userinfo, query, fragment, whitespace or (unless allowed) path, so what is validated is exactly
    what is used."""
    if not isinstance(v, str) or v != v.strip() or any(ord(ch) < 33 or ch == "\\" for ch in v):
        raise ValueError("must be a clean http(s) URL without whitespace or backslashes")
    parts = urlsplit(v)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("must be an http(s) URL with a host")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("credentials must not be embedded in URLs; use the dedicated settings")
    if parts.query or parts.fragment or "?" in v or "#" in v:
        raise ValueError("a URL must not carry a query string or fragment")
    if not allow_path and parts.path not in {"", "/"}:
        raise ValueError("a URL must not carry a path")
    parts.port  # noqa: B018 - raises ValueError for an out-of-range or non-numeric port
    return v.rstrip("/")


def effective_pg_destination(
    dsn: str, *, require_explicit: bool = False
) -> tuple[str, int | None, str]:
    """The (host, port, dbname) libpq will really connect to, or ``ValueError`` (secret-free).

    A URI can override its own path/port/host through query parameters (``?dbname=x&port=y``) and
    libpq would obey; so only parameters that cannot move the destination are accepted, and the URI
    view is compared with libpq's own parse. ``require_explicit`` additionally demands a host, a
    port and a database name in the URI, so no environment default can fill them in."""
    parts = urlsplit(dsn)
    if parts.scheme not in {"postgresql", "postgres"} or not parts.hostname:
        raise ValueError("must be a postgresql:// URL with a host")
    if any(k not in SAFE_PG_QUERY_KEYS for k, _ in parse_qsl(parts.query, keep_blank_values=True)):
        raise ValueError(
            "database_url: query parameters may only be " + ", ".join(sorted(SAFE_PG_QUERY_KEYS))
        )
    try:
        info = psycopg.conninfo.conninfo_to_dict(dsn)
        port = parts.port
    except Exception:
        raise ValueError("database_url is not a valid libpq connection URI") from None
    host = str(info.get("host", ""))
    dbname = str(info.get("dbname", ""))
    if (
        "," in host
        or "," in str(info.get("port", ""))
        or info.get("hostaddr")
        or info.get("service")
    ):
        raise ValueError("database_url: multi-host, hostaddr and service forms are refused")
    if host.lower() != parts.hostname.lower() or dbname != unquote(parts.path.lstrip("/")):
        raise ValueError("database_url: the effective destination differs from the URI")
    if str(info.get("port", "")) != (str(port) if port is not None else ""):
        raise ValueError("database_url: the effective port differs from the URI")
    if require_explicit and (port is None or not dbname):
        raise ValueError("database_url must name host, port and database explicitly")
    return host, port, dbname


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CONTEXTFORGE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # .env also carries POSTGRES_* values consumed by docker compose
        frozen=True,
        hide_input_in_errors=True,  # a validation error never echoes the (possibly secret) input
    )

    # --- datastores -------------------------------------------------------------------
    database_url: SecretStr | None = None
    opensearch_url: str = "http://127.0.0.1:9200"
    # Phase 6: several endpoints of ONE cluster (client-side round-robin with dead-node retry).
    # Empty means "just opensearch_url". Every URL is validated like opensearch_url.
    opensearch_urls: list[str] = Field(default_factory=list)
    # Optional: the cluster name the public profile must see on every endpoint (identity pin).
    opensearch_cluster_name: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
    index_shards: int = Field(1, ge=1, le=12)  # applied only when an index is CREATED
    index_replicas: int = Field(0, ge=0, le=5)
    opensearch_username: str | None = None
    opensearch_password: SecretStr | None = None
    opensearch_verify_certs: bool = True
    opensearch_ca_certs: Path | None = None
    opensearch_alias: str = Field("contextforge-records", pattern=r"^[a-z][a-z0-9_-]{2,60}$")
    index_generation: int = Field(1, ge=1, le=999)  # >1 after a same-version repair rebuild
    index_schema_version: int = Field(3, ge=2, le=3)  # 2 only while serving the rollback index
    opensearch_timeout_s: float = Field(5.0, gt=0, le=30)
    search_timeout_ms: int = Field(3000, ge=100, le=30000)
    allow_insecure_remote: bool = False  # permit plain http:// to a non-loopback datastore

    # Phase 6: deployment profile. `dev` is the local development stack (everything incl. the
    # synthetic sandbox); `public` is the documentation-only candidate profile, which must use its
    # own PostgreSQL database (name ends `_public`) and its own physical index (alias `cfpub-*`).
    profile: Literal["dev", "public"] = "dev"

    # --- API bounds -------------------------------------------------------------------
    api_host: str = "127.0.0.1"
    api_port: int = Field(8000, ge=1, le=65535)
    max_query_chars: int = Field(256, ge=8, le=1024)
    max_result_limit: int = Field(50, ge=1, le=100)
    max_result_window: int = Field(100, ge=1, le=1000)  # offset + limit
    max_concurrent_searches: int = Field(16, ge=1, le=256)

    # --- GitHub issues connector (opt-in via CLI --live; unauthenticated by default) ------
    github_api_base_url: str = "https://api.github.com"
    github_token: SecretStr | None = None  # optional read-only token; never logged or returned
    github_repos: list[str] = Field(default_factory=lambda: ["fastapi/fastapi"])
    github_timeout_s: float = Field(15.0, gt=0, le=60)
    github_max_retries: int = Field(3, ge=0, le=6)
    github_per_page: int = Field(100, ge=1, le=100)
    github_max_pages_per_run: int = Field(20, ge=1, le=50)
    github_max_issues_per_run: int = Field(200, ge=1, le=2000)
    github_rate_limit_reserve: int = Field(5, ge=0, le=1000)
    github_max_rate_limit_wait_s: float = Field(60.0, ge=0, le=900)
    title_max_chars: int = Field(300, ge=20, le=1000)
    content_max_chars: int = Field(4000, ge=200, le=20000)

    # --- documentation corpus (pinned git snapshots; download is an explicit CLI opt-in) ----
    docs_repos: list[str] = Field(default_factory=lambda: sorted(ALLOWED_GIT_DOC_SOURCES))
    corpus_cache_dir: Path = Path("data/local/corpus/snapshots")  # git-ignored, local only

    # --- local embeddings + retrieval (Phase 2) -----------------------------------------
    model_dir: Path = Path("data/local/models")  # git-ignored; weights are never committed
    embedding_batch_size: int = Field(16, ge=1, le=64)
    embedding_threads: int = Field(4, ge=1, le=8)
    rrf_k: int = Field(60, ge=1, le=1000)  # reciprocal-rank-fusion constant
    candidate_depth: int = Field(100, ge=10, le=500)  # per-arm candidates fed to fusion
    # Phase 4: deadline for the authority verification step (connect + snapshot reads). When it is
    # exceeded the request FAILS CLOSED (503); unverified candidates are never returned.
    verify_timeout_ms: int = Field(2000, ge=100, le=30000)
    sandbox_session_max_ttl_s: int = Field(8 * 3600, ge=60, le=24 * 3600)
    context_default_budget_tokens: int = Field(2000, ge=64, le=32000)
    context_max_budget_tokens: int = Field(8000, ge=64, le=32000)
    context_max_items: int = Field(20, ge=1, le=50)
    context_max_response_bytes: int = Field(65536, ge=4096, le=1048576)

    # --- indexing worker / outbox (Phase 3) ---------------------------------------------
    worker_batch_size: int = Field(10, ge=1, le=100)
    worker_concurrency: int = Field(1, ge=1, le=8)
    worker_lease_seconds: float = Field(60.0, ge=5, le=900)  # must exceed a batch's worst case
    worker_max_attempts: int = Field(6, ge=1, le=20)
    worker_backoff_base_s: float = Field(2.0, gt=0, le=60)
    worker_backoff_cap_s: float = Field(300.0, ge=1, le=3600)
    worker_poll_interval_s: float = Field(1.0, ge=0.05, le=60)
    # A TARGET (not a guarantee): p95 enqueue->searchable on the local single-node stack.
    freshness_target_p95_s: float = Field(5.0, gt=0)

    # --- logging ----------------------------------------------------------------------
    log_level: str = Field("INFO", pattern=r"^(DEBUG|INFO|WARNING|ERROR)$")

    @field_validator("opensearch_url")
    @classmethod
    def _valid_opensearch_url(cls, v: str) -> str:
        return canonical_http_url(v)

    @field_validator("github_api_base_url")
    @classmethod
    def _valid_github_url(cls, v: str) -> str:
        return canonical_http_url(v, allow_path=True)

    @field_validator("opensearch_urls")
    @classmethod
    def _valid_opensearch_urls(cls, v: list[str]) -> list[str]:
        urls = [canonical_http_url(u) for u in v]  # the SAME validator as the singleton
        if len(set(urls)) != len(urls):
            raise ValueError("duplicate OpenSearch endpoints")
        return urls

    @field_validator("github_repos")
    @classmethod
    def _repos_allowlisted(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("at least one repository is required")
        normalized = [r.strip().lower() for r in v]
        unknown = [r for r in normalized if r not in ALLOWED_GITHUB_ISSUE_SOURCES]
        if unknown:
            allowed = sorted(ALLOWED_GITHUB_ISSUE_SOURCES)
            raise ValueError(f"not in the source allowlist {allowed}: {unknown}")
        return list(dict.fromkeys(normalized))

    @field_validator("docs_repos")
    @classmethod
    def _docs_allowlisted(cls, v: list[str]) -> list[str]:
        normalized = [r.strip().lower() for r in v]
        unknown = [r for r in normalized if r not in ALLOWED_GIT_DOC_SOURCES]
        if unknown:
            raise ValueError(
                f"not in the documentation allowlist {sorted(ALLOWED_GIT_DOC_SOURCES)}: {unknown}"
            )
        return list(dict.fromkeys(normalized))

    @field_validator("database_url")
    @classmethod
    def _valid_database_url(cls, v: SecretStr | None) -> SecretStr | None:
        if v is None:
            return v
        raw = v.get_secret_value()
        parts = urlsplit(raw)
        effective_pg_destination(raw)  # secret-free ValueError for any ambiguous/overriding form
        if (parts.password or "") in {PLACEHOLDER_SECRET, ""}:
            raise ValueError("database password is missing or still the documented placeholder")
        return v

    @model_validator(mode="after")
    def _cross_checks(self) -> Self:
        if (self.opensearch_username is None) != (self.opensearch_password is None):
            raise ValueError("opensearch_username and opensearch_password must be set together")
        if (
            self.opensearch_password
            and self.opensearch_password.get_secret_value() == PLACEHOLDER_SECRET
        ):
            raise ValueError("opensearch password is still the documented placeholder")
        for url in self.all_opensearch_urls():
            os_parts = urlsplit(url)
            remote = os_parts.hostname not in LOOPBACK_HOSTS
            if remote and os_parts.scheme == "http" and not self.allow_insecure_remote:
                raise ValueError(
                    "plain http:// to a non-loopback OpenSearch host is refused; use https:// "
                    "or set CONTEXTFORGE_ALLOW_INSECURE_REMOTE=true knowingly"
                )
            if self.opensearch_username and os_parts.scheme == "http" and remote:
                raise ValueError(
                    "refusing to send OpenSearch credentials over plain http to a remote host"
                )
        self._check_profile()
        if (
            self.opensearch_urls
            and "opensearch_url" in self.model_fields_set
            and self.opensearch_url not in self.opensearch_urls
        ):
            raise ValueError(
                "opensearch_url is not one of opensearch_urls: contradictory endpoint settings"
            )
        if self.api_host not in LOOPBACK_HOSTS and not self.allow_insecure_remote:
            raise ValueError(
                "api_host must be loopback unless CONTEXTFORGE_ALLOW_INSECURE_REMOTE=true "
                "(Phase 1 has no authentication or rate limiting in front of the API)"
            )
        if self.github_api_base_url.startswith("http://"):
            raise ValueError("github_api_base_url must use https")
        if self.max_result_limit > self.max_result_window:
            raise ValueError("max_result_limit must not exceed max_result_window")
        if self.worker_backoff_cap_s < self.worker_backoff_base_s:
            raise ValueError("worker_backoff_cap_s must be >= worker_backoff_base_s")
        if self.max_result_window > self.candidate_depth:
            raise ValueError(
                "candidate_depth must be >= max_result_window so every page of a fused ranking "
                "is backed by real candidates"
            )
        return self

    def _check_profile(self) -> None:
        """Cross-profile misconfiguration is refused at configuration time (fail closed). The
        database identity checked is the EFFECTIVE libpq destination, not just the URI path."""
        db_name = ""
        db_port: int | None = None
        if self.database_url is not None:
            _, db_port, db_name = effective_pg_destination(
                self.database_url.get_secret_value(), require_explicit=self.profile == "public"
            )
        ports = {urlsplit(u).port for u in self.all_opensearch_urls()}
        if self.profile == "public":
            if self.database_url is not None and not db_name.endswith("_public"):
                raise ValueError("public profile: the database name must end with _public")
            if not self.opensearch_alias.startswith("cfpub-"):
                raise ValueError("public profile: the index alias must start with cfpub-")
            if db_port == DEV_POSTGRES_PORT or DEV_OPENSEARCH_PORT in ports:
                raise ValueError(
                    "public profile: refusing the development datastore ports "
                    f"({DEV_POSTGRES_PORT}/{DEV_OPENSEARCH_PORT})"
                )
            if self.github_token is not None:
                raise ValueError("public profile: no GitHub credential may be configured")
            if any(os.environ.get(name) for name in PG_REDIRECTING_ENV):
                raise ValueError(
                    "public profile: refusing environment variables that redirect libpq "
                    f"({', '.join(PG_REDIRECTING_ENV)})"
                )
        else:
            if db_name.endswith("_public") or self.opensearch_alias.startswith("cfpub-"):
                raise ValueError("dev profile: refusing a public-profile database or alias")

    def all_opensearch_urls(self) -> list[str]:
        return list(self.opensearch_urls) or [self.opensearch_url]

    def redacted(self) -> dict[str, object]:
        """Settings safe to print: secrets are masked, URLs carry no credentials."""
        data = self.model_dump(mode="json")
        for key in ("database_url", "opensearch_password", "github_token"):
            data[key] = "<set>" if getattr(self, key) is not None else None
        return data


def load_settings() -> Settings:
    """Load settings and convert validation failures into a secret-free ``ConfigError``."""
    from pydantic import ValidationError

    try:
        env_file = os.environ.get(
            "CONTEXTFORGE_ENV_FILE", ".env"
        )  # a profile can have its own file
        return Settings(_env_file=env_file)
    except ValidationError as exc:
        # Do not echo input values: they may be secrets.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '<config>'}: {e['msg']}" for e in exc.errors()
        )
        raise ConfigError(f"invalid configuration: {problems}") from None
