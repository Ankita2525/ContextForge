"""FastAPI application: verified public search, sandbox search and the Context API.

Scope is fixed server-side. There is no corpus, tenant, role or group parameter anywhere; the
only client-supplied credential is the demo bearer token on the ``/v1/sandbox/*`` routes, which is
resolved to an identity by PostgreSQL. The public routes never read credentials at all. Every
route that returns indexed content goes through ``VerifiedRetriever`` (fresh authority
verification before ranking and pagination); nothing here can reach the engine directly. The
application never substitutes a fake backend; tests inject one explicitly through ``create_app``.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from contextforge import __version__
from contextforge.access.tokens import parse_bearer
from contextforge.api.schemas import (
    CheckResult,
    ContextRequest,
    ContextResponse,
    ErrorResponse,
    HealthResponse,
    ReadyResponse,
    SearchResponse,
    SourcesResponse,
    SourceStatus,
)
from contextforge.api.views import context_response, search_response
from contextforge.config import Settings, load_settings
from contextforge.db.store import RecordStore, connect
from contextforge.domain import PUBLIC_CORPUS_ID, clean_text
from contextforge.logging_setup import configure_logging
from contextforge.profile import ALLOWED_SOURCE_KEYS, ProfileViolation, verify_public_profile
from contextforge.retrieval.embeddings import ModelUnavailable
from contextforge.retrieval.online import ScopeKind, VerifiedResult, VerifiedRetriever
from contextforge.retrieval.runtime import MODEL_SPEC, embedder_provider
from contextforge.retrieval.service import (
    EmbedderProvider,
    RetrievalRequest,
    RetrievalService,
    SemanticUnavailable,
)
from contextforge.retrieval.verify import (
    Authority,
    AuthorityGate,
    AuthorityUnavailable,
    Unauthenticated,
    UnavailableAuthority,
)
from contextforge.search.backend import (
    BackendError,
    BackendTimeout,
    SearchBackend,
)
from contextforge.search.opensearch_backend import OpenSearchBackend, endpoint_clients
from contextforge.sources import (
    ALLOWED_GIT_DOC_SOURCES,
    ALLOWED_GITHUB_ISSUE_SOURCES,
    CONTENT_NOTICE,
    RIGHTS_LICENSED,
    RIGHTS_LOCAL_ONLY,
)

log = logging.getLogger("contextforge.api")

KNOWN_REPOS = frozenset(ALLOWED_GITHUB_ISSUE_SOURCES) | frozenset(ALLOWED_GIT_DOC_SOURCES)
REPO_RE = re.compile(r"^[a-z0-9._-]{1,100}/[a-z0-9._-]{1,100}$")
MAX_BODY_BYTES = 8192
# The complete set of request parameter/field names we define; anything else is never echoed.
KNOWN_FIELDS = frozenset(
    {"q", "limit", "offset", "repo", "state", "source_type", "mode", "unit", "allow_degraded",
     "query", "max_items", "token_budget", "body"}
)  # fmt: skip
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
    504: {"model": ErrorResponse},
}


class ConcurrencyGate:
    """Caps in-flight searches; excess requests fail fast instead of queueing unboundedly."""

    def __init__(self, limit: int) -> None:
        self._sem = threading.BoundedSemaphore(limit)

    def acquire(self) -> bool:
        return self._sem.acquire(blocking=False)

    def release(self) -> None:
        self._sem.release()


def _error(request: Request, status: int, code: str, message: str, **headers: str) -> JSONResponse:
    rid = getattr(request.state, "request_id", "unknown")
    return JSONResponse(
        {"error": {"code": code, "message": message, "request_id": rid}},
        status_code=status,
        headers=headers or None,
    )


def _real_profile_check(cfg: Settings, backend: SearchBackend) -> Callable[[], list[str]] | None:
    client = getattr(backend, "client", None)
    if cfg.database_url is None or client is None:
        return None
    dsn = cfg.database_url.get_secret_value()
    alias = cfg.opensearch_alias
    expected_index = getattr(backend, "index_name", None)
    endpoints = endpoint_clients(cfg) if len(cfg.all_opensearch_urls()) > 1 else []

    def check() -> list[str]:
        try:
            with connect(dsn) as conn:
                return verify_public_profile(
                    conn,
                    client,
                    alias,
                    expected_index=expected_index,
                    endpoint_clients=endpoints,
                    expected_cluster_name=cfg.opensearch_cluster_name,
                )
        except Exception:
            return ["profile_check_failed"]  # unreachable datastores also fail closed

    return check


def create_app(
    settings: Settings | None = None,
    backend: SearchBackend | None = None,
    db_check: Callable[[], None] | None = None,
    embedders: EmbedderProvider | None = None,
    authority: Authority | None = None,
    profile_check: Callable[[], list[str]] | None = None,
) -> FastAPI:
    """Build the app. ``backend``/``embedders``/``authority`` are test hooks; production builds
    the real ones. With no authority database configured every search fails closed."""
    cfg = settings or load_settings()
    configure_logging(cfg.log_level)
    search_backend: SearchBackend = backend or OpenSearchBackend.from_settings(
        cfg, model_key=MODEL_SPEC.key
    )
    provider = embedders if embedders is not None else embedder_provider(cfg)
    if authority is None:
        authority = (
            AuthorityGate(
                cfg.database_url.get_secret_value(), cfg.verify_timeout_ms, profile=cfg.profile
            )
            if cfg.database_url is not None
            else UnavailableAuthority()
        )
    retrieval = VerifiedRetriever(RetrievalService(search_backend, provider), authority)
    check_profile = profile_check
    if cfg.profile == "public" and check_profile is None:
        check_profile = _real_profile_check(cfg, search_backend)
    if cfg.profile == "public":
        # Fail closed at startup: the public API does not start against datastores that are not
        # physically the documentation-only profile (the details are logged as codes only).
        problems = check_profile() if check_profile else ["no_profile_check"]
        if problems:
            log.error("public profile violation", extra={"problems": sorted(set(problems))})
            raise ProfileViolation("public profile verification failed")
    gate = ConcurrencyGate(cfg.max_concurrent_searches)

    app = FastAPI(
        title="ContextForge",
        version=__version__,
        description=(
            "Phase 4: BM25, vector and hybrid search over real public documentation/issues and "
            "an isolated SYNTHETIC enterprise sandbox, with server-resolved identity and fresh "
            "authority verification of every result, plus a token-budgeted Context API. Demo "
            "bearer sessions are issued by a local operator CLI; this is not a production IdP."
        ),
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.search_gate = gate

    # ---------------------------------------------------------------- middleware
    @app.middleware("http")
    async def request_context(request: Request, call_next: Any) -> Response:
        request.state.request_id = uuid.uuid4().hex  # never trust a client-supplied ID
        started = time.perf_counter()
        declared = request.headers.get("content-length", "0")
        if not declared.isdigit() or int(declared) > MAX_BODY_BYTES:
            response = _error(request, 413, "payload_too_large", "request body too large")
        else:
            response = await call_next(request)
        route = request.scope.get("route")
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        log.info(
            "request",
            extra={
                "request_id": request.state.request_id,
                "method": request.method,
                "route": getattr(route, "path", "<unmatched>"),  # template, never the raw query
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return response

    # ---------------------------------------------------------------- error handling
    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Only names of OUR parameters are echoed: an unknown field name is attacker-chosen text
        # and must not be reflected (or logged), so it is reported as "<unknown>".
        names = {str(e["loc"][-1]) for e in exc.errors() if e.get("loc")}
        fields = sorted({n if n in KNOWN_FIELDS else "<unknown>" for n in names})
        return _error(request, 422, "invalid_request", f"invalid parameter(s): {', '.join(fields)}")

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {422: "invalid_request", 429: "too_many_requests", 503: "unavailable"}.get(
            exc.status_code, "http_error"
        )
        return _error(request, exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.error(
            "unhandled error",
            extra={"request_id": request.state.request_id, "kind": type(exc).__name__},
            exc_info=exc,
        )
        return _error(request, 500, "internal_error", "internal error")

    @app.exception_handler(Unauthenticated)
    async def _unauthenticated(request: Request, exc: Unauthenticated) -> JSONResponse:
        # One body and status for missing, malformed, unknown, expired, revoked and deactivated.
        return _error(
            request, 401, "unauthenticated", "authentication required",
            **{"WWW-Authenticate": "Bearer"},
        )  # fmt: skip

    @app.exception_handler(AuthorityUnavailable)
    async def _authority(request: Request, exc: AuthorityUnavailable) -> JSONResponse:
        # Fail closed. Same public body as a search-engine outage: no hint which dependency.
        log.error("authority unavailable", extra={"request_id": request.state.request_id})
        return _error(request, 503, "search_unavailable", "search is temporarily unavailable")

    @app.exception_handler(BackendTimeout)
    async def _timeout(request: Request, exc: BackendTimeout) -> JSONResponse:
        log.warning("search timeout", extra={"request_id": request.state.request_id})
        return _error(request, 504, "search_timeout", "search timed out")

    @app.exception_handler(SemanticUnavailable)
    async def _semantic(request: Request, exc: SemanticUnavailable) -> JSONResponse:
        log.warning(
            "semantic mode unavailable",
            extra={"request_id": request.state.request_id, "reason": exc.code},
        )
        return _error(
            request,
            503,
            "semantic_unavailable",
            f"semantic search is unavailable ({exc.code}); retry with mode=bm25 or "
            "allow_degraded=true (the response will say it is lexical)",
        )

    @app.exception_handler(BackendError)
    async def _backend(request: Request, exc: BackendError) -> JSONResponse:
        # Detail goes to the log only; clients get a generic message.
        log.error(
            "search backend failure",
            extra={"request_id": request.state.request_id, "kind": type(exc).__name__},
            exc_info=exc,
        )
        return _error(request, 503, "search_unavailable", "search is temporarily unavailable")

    # ---------------------------------------------------------------- dependencies
    def release_slot(request: Request) -> None:
        """Idempotent: the slot is released when the HANDLER finishes (not after the response has
        been written), so a client that issues its next request the instant it receives a
        response cannot be refused by a slot that is merely waiting for response teardown."""
        if getattr(request.state, "slot_held", False):
            request.state.slot_held = False
            gate.release()

    def search_slot(request: Request) -> Iterator[None]:
        if not gate.acquire():
            raise HTTPException(status_code=429, detail="too many concurrent searches")
        request.state.slot_held = True
        try:
            yield
        finally:
            release_slot(request)  # safety net: error paths that never reached the handler

    # ---------------------------------------------------------------- routes
    @app.get("/healthz", response_model=HealthResponse, tags=["ops"])
    def healthz() -> HealthResponse:
        """Liveness only: the process is up. Makes no dependency calls."""
        return HealthResponse(status="ok", version=__version__)

    @app.get(
        "/readyz",
        response_model=ReadyResponse,
        responses={503: {"model": ReadyResponse}},
        tags=["ops"],
    )
    def readyz(response: Response) -> ReadyResponse:
        """Readiness: search backend + index mapping, and PostgreSQL if configured."""
        checks: dict[str, CheckResult] = {}
        h = search_backend.health()
        checks["search"] = CheckResult(ok=h.ok, detail=h.detail)
        if cfg.database_url is None and db_check is None:
            # Phase 4: every result is verified against the authority, so it is required.
            checks["database"] = CheckResult(ok=False, detail="authority database not configured")
        else:
            try:
                if db_check is not None:
                    db_check()
                else:
                    assert cfg.database_url is not None
                    with connect(cfg.database_url.get_secret_value()) as conn:
                        conn.execute("SELECT 1")
                checks["database"] = CheckResult(ok=True, detail="ok")
            except Exception:
                log.warning("database readiness check failed", exc_info=True)
                checks["database"] = CheckResult(ok=False, detail="database unreachable")
        if cfg.profile == "public":
            try:
                ok = not (check_profile() if check_profile else ["no_profile_check"])
            except Exception:
                ok = False
            # Generic on purpose: no corpus names, counts of anything else, or credentials.
            checks["profile"] = CheckResult(
                ok=ok, detail="public profile verified" if ok else "public profile check failing"
            )
        ready = all(c.ok for c in checks.values())
        response.status_code = 200 if ready else 503
        return ReadyResponse(
            status="ready" if ready else "not_ready",
            checks=checks,
            capabilities=_capabilities(ready),
        )

    def _capabilities(lexical_ready: bool) -> dict[str, CheckResult]:
        caps = {"bm25": CheckResult(ok=lexical_ready, detail="lexical search over the real index")}
        semantic_ok, detail = False, "index has no vector field"
        if not lexical_ready:
            detail = "search backend is not ready"
        elif search_backend.supports_vectors:
            try:
                loaded = provider.get()
                with_vec, active = search_backend.vector_coverage()
                semantic_ok = with_vec > 0
                detail = (
                    f"model {loaded.model_key} loaded; "
                    f"{with_vec} of {active} active documents have a vector"
                    + ("" if with_vec == active else " (partial: vector/hybrid cover only those)")
                )
            except ModelUnavailable:
                detail = "embedding model is not available locally (run `contextforge model fetch`)"
            except BackendError:
                detail = "vector coverage could not be determined"
        caps["vector"] = CheckResult(ok=semantic_ok, detail=detail)
        caps["hybrid"] = CheckResult(ok=semantic_ok, detail=detail)
        return caps

    def _validated(text: str, limit: int, offset: int, repo: str | None) -> tuple[str, str | None]:
        cleaned, _ = clean_text(text, cfg.max_query_chars + 1)
        if not cleaned or len(cleaned) > cfg.max_query_chars:
            raise _bad("q", f"must be 1-{cfg.max_query_chars} characters")
        if limit > cfg.max_result_limit:
            raise _bad("limit", f"must be <= {cfg.max_result_limit}")
        if offset + limit > cfg.max_result_window:
            raise _bad("offset", f"offset + limit must be <= {cfg.max_result_window}")
        if repo is not None:
            repo = repo.lower()
            if not REPO_RE.match(repo) or repo not in KNOWN_REPOS:
                raise _bad("repo", "not an allowlisted repository")
        return cleaned, repo

    def _bearer(request: Request) -> str | None:
        return parse_bearer(request.headers.get("authorization"))

    def _log_search(request: Request, res: VerifiedResult, text: str, route: str) -> None:
        log.info(
            "search",
            extra={
                "request_id": request.state.request_id,
                "route": route,
                "query_length": len(text),  # query text itself is never logged
                "mode": res.mode_served,
                "unit": res.unit,
                "hits": len(res.hits),
                "suppressed": res.suppressed,  # internal metric; never in a response
                "degraded": res.degraded.reason if res.degraded else None,
                "timings_ms": res.timings_ms,
            },
        )

    def _search(
        request: Request, kind: ScopeKind, params: dict[str, Any], limit: int, offset: int
    ) -> SearchResponse:
        try:
            return _search_inner(request, kind, params, limit, offset)
        finally:
            release_slot(request)

    def _search_inner(
        request: Request, kind: ScopeKind, params: dict[str, Any], limit: int, offset: int
    ) -> SearchResponse:
        text, repo = _validated(params["q"], limit, offset, params["repo"])
        res = retrieval.search(
            RetrievalRequest(
                text=text, mode=params["mode"], unit=params["unit"], limit=limit, offset=offset,
                depth=cfg.candidate_depth, rrf_k=cfg.rrf_k, repo=repo, state=params["state"],
                source_type=params["source_type"], allow_degraded=params["allow_degraded"],
            ),
            kind,
            _bearer(request) if kind == "sandbox" else None,
        )  # fmt: skip
        _log_search(request, res, text, f"{kind}.search")
        return search_response(
            res, request_id=request.state.request_id, query=text, limit=limit, offset=offset,
            rrf_k=cfg.rrf_k,
        )  # fmt: skip

    @app.get(
        "/v1/public/search",
        response_model=SearchResponse,
        responses=ERROR_RESPONSES,
        tags=["search"],
        dependencies=[Depends(search_slot)],
    )
    def public_search(
        request: Request,
        q: Annotated[
            str,
            Query(min_length=1, max_length=1024, description="Search text (BM25 over title/body)."),
        ],
        limit: Annotated[int, Query(ge=1)] = 10,
        offset: Annotated[int, Query(ge=0)] = 0,
        repo: Annotated[str | None, Query(description="owner/name of an allowlisted repo")] = None,
        state: Literal["open", "closed"] | None = None,
        source_type: Literal["github_issue", "doc_section"] | None = None,
        mode: Annotated[
            Literal["bm25", "vector", "hybrid"],
            Query(description="bm25 (default), vector (k-NN) or hybrid (RRF)."),
        ] = "bm25",
        unit: Annotated[
            Literal["section", "document"],
            Query(
                description="Return indexed sections, or collapse to the best section per document."
            ),
        ] = "section",
        allow_degraded: Annotated[
            bool,
            Query(description="If a semantic mode is unavailable, serve LABELLED lexical results."),
        ] = False,
    ) -> SearchResponse:
        """Public search over the real public corpus. Never reads credentials; never widens."""
        return _search(
            request, "public",
            dict(q=q, repo=repo, state=state, source_type=source_type, mode=mode, unit=unit,
                 allow_degraded=allow_degraded),
            limit, offset,
        )  # fmt: skip

    if cfg.profile == "dev":  # the public profile has NO sandbox routes (not hidden: absent)

        @app.get(
            "/v1/sandbox/search",
            response_model=SearchResponse,
            responses=ERROR_RESPONSES,
            tags=["sandbox"],
            dependencies=[Depends(search_slot)],
        )
        def sandbox_search(
            request: Request,
            q: Annotated[str, Query(min_length=1, max_length=1024)],
            limit: Annotated[int, Query(ge=1)] = 10,
            offset: Annotated[int, Query(ge=0)] = 0,
            mode: Literal["bm25", "vector", "hybrid"] = "bm25",
            unit: Literal["section", "document"] = "section",
            allow_degraded: bool = False,
        ) -> SearchResponse:
            """SYNTHETIC enterprise sandbox search. Requires ``Authorization: Bearer <demo token>``;
            the tenant, principal and groups come from PostgreSQL, never from the request."""
            return _search(
                request, "sandbox",
                dict(q=q, repo=None, state=None, source_type=None, mode=mode, unit=unit,
                     allow_degraded=allow_degraded),
                limit, offset,
            )  # fmt: skip

    def _context(request: Request, kind: ScopeKind, body: ContextRequest) -> ContextResponse:
        try:
            text, _ = _validated(body.query, 1, 0, None)
            if not 1 <= body.max_items <= cfg.context_max_items:
                raise _bad("max_items", f"must be 1-{cfg.context_max_items}")
            budget = body.token_budget or cfg.context_default_budget_tokens
            if not 64 <= budget <= cfg.context_max_budget_tokens:
                raise _bad("token_budget", f"must be 64-{cfg.context_max_budget_tokens}")
            res = retrieval.search(
                RetrievalRequest(
                    text=text, mode=body.mode, unit="document", limit=body.max_items, offset=0,
                    depth=cfg.candidate_depth, rrf_k=cfg.rrf_k, allow_degraded=body.allow_degraded,
                ),
                kind,
                _bearer(request) if kind == "sandbox" else None,
            )  # fmt: skip
            _log_search(request, res, text, f"{kind}.context")
            return context_response(
                res, request_id=request.state.request_id, query=text, budget=budget,
                max_items=body.max_items, max_bytes=cfg.context_max_response_bytes,
            )  # fmt: skip

        finally:
            release_slot(request)

    @app.post(
        "/v1/public/context",
        response_model=ContextResponse,
        responses=ERROR_RESPONSES,
        tags=["context"],
        dependencies=[Depends(search_slot)],
    )
    def public_context(request: Request, body: ContextRequest) -> ContextResponse:
        """Verified, token-budgeted evidence from the real PUBLIC corpus. No credentials read."""
        return _context(request, "public", body)

    if cfg.profile == "dev":

        @app.post(
            "/v1/sandbox/context",
            response_model=ContextResponse,
            responses=ERROR_RESPONSES,
            tags=["context"],
            dependencies=[Depends(search_slot)],
        )
        def sandbox_context(request: Request, body: ContextRequest) -> ContextResponse:
            """Verified, token-budgeted evidence from the caller's SYNTHETIC sandbox tenant."""
            return _context(request, "sandbox", body)

    @app.get(
        "/v1/public/sources",
        response_model=SourcesResponse,
        responses=ERROR_RESPONSES,
        tags=["search"],
    )
    def public_sources(request: Request) -> SourcesResponse:
        """Allowlisted sources with provenance and last-sync status (from PostgreSQL)."""
        if cfg.database_url is None:
            raise HTTPException(status_code=503, detail="sync status is not configured")
        if cfg.profile == "public":  # never describe a corpus whose profile check is failing
            try:
                healthy = not (check_profile() if check_profile else ["no_profile_check"])
            except Exception:
                healthy = False
            if not healthy:
                raise HTTPException(status_code=503, detail="sync status is unavailable")
        try:
            with RecordStore.open(cfg.database_url.get_secret_value()) as store:
                states = {
                    s.source_key: s
                    for s in store.list_sync_states()
                    if s.corpus_id == PUBLIC_CORPUS_ID  # public surface: public corpus only
                    and (cfg.profile == "dev" or s.source_key in ALLOWED_SOURCE_KEYS)
                }
        except Exception:
            log.error("sync status unavailable", exc_info=True)
            raise HTTPException(status_code=503, detail="sync status is unavailable") from None
        sources: list[SourceStatus] = []
        for src in ALLOWED_GITHUB_ISSUE_SOURCES.values() if cfg.profile == "dev" else ():
            st = states.get(src.source_key)
            sources.append(
                SourceStatus(
                    source_key=src.source_key,
                    source_type=src.source_type.value,
                    source_url=f"https://github.com/{src.repo}",
                    repository_license_spdx=src.repository_license_spdx,
                    repository_license_url=src.repository_license_url,
                    attribution=src.attribution,
                    content_notice=CONTENT_NOTICE,
                    last_status=st.last_status if st else "never",
                    last_attempt_at=st.last_attempt_at if st else None,
                    last_success_at=st.last_success_at if st else None,
                    checkpoint_since=(st.checkpoint or {}).get("since") if st else None,
                    checkpoint_resume_after=((st.checkpoint or {}).get("resume") or {}).get("after")
                    if st
                    else None,
                    bootstrap=(st.checkpoint or {}).get("bootstrap") if st else None,
                    last_error=st.last_error if st else None,
                    last_run=st.last_run if st else {},
                    rights_status=RIGHTS_LOCAL_ONLY,
                    snapshot=None,
                )
            )
        for dsrc in ALLOWED_GIT_DOC_SOURCES.values():
            st = states.get(dsrc.source_key)
            cp = (st.checkpoint or {}) if st else {}
            sources.append(
                SourceStatus(
                    source_key=dsrc.source_key,
                    source_type="doc_section",
                    source_url=f"https://github.com/{dsrc.repo}/tree/{dsrc.commit}",
                    repository_license_spdx=dsrc.repository_license_spdx,
                    repository_license_url=dsrc.repository_license_url,
                    attribution=dsrc.attribution,
                    content_notice=CONTENT_NOTICE,
                    last_status=st.last_status if st else "never",
                    last_attempt_at=st.last_attempt_at if st else None,
                    last_success_at=st.last_success_at if st else None,
                    checkpoint_since=None,
                    checkpoint_resume_after=None,
                    bootstrap=None,
                    last_error=st.last_error if st else None,
                    last_run=st.last_run if st else {},
                    rights_status=RIGHTS_LICENSED,
                    snapshot={
                        "pinned_commit": dsrc.commit,
                        "ingested_commit": cp.get("commit"),
                        "commit_time": cp.get("commit_time"),
                        "corpus_fingerprint_sha256": cp.get("corpus_fingerprint_sha256"),
                        "documents": cp.get("documents"),
                        "sections": cp.get("sections"),
                        "semantics": "pinned snapshot, not live; updates need a new pinned commit",
                    },
                )
            )
        return SourcesResponse(
            request_id=request.state.request_id,
            note=(
                "Syncs are manual/scheduled batch runs, not real time. last_success_at is the last "
                "complete successful run; checkpoint_since is the source-update watermark reached."
            ),
            sources=sources,
        )

    return app


def _bad(field: str, message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=f"invalid parameter {field}: {message}")
