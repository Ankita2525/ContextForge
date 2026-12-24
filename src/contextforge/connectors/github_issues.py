"""Bounded, read-only GitHub public-issues connector.

* Only allowlisted repositories (``contextforge.sources``); license re-verified live.
* Unauthenticated by default (60 req/h); an optional token is only ever sent to the
  configured API host and is never logged.
* Honors ``X-RateLimit-*`` / ``Retry-After``; gives up (checkpoint untouched) rather than
  waiting for long windows.  Uses ETag conditional requests for the first page.
* Pull requests are excluded. Author identities, comments and attachments are not stored.
* Everything fetched is untrusted: the issue URL is rebuilt and cross-checked, text is
  sanitized and capped.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from contextforge.domain import (
    RecordDraft,
    SourceType,
    clean_text,
    make_source_id,
    scrub_sensitive,
)
from contextforge.sources import GitHubRepoSource

log = logging.getLogger("contextforge.connectors.github")

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_LABELS = 20
USER_AGENT = "contextforge-phase1-connector (read-only; local development)"

RunMode = Literal["bootstrap", "incremental"]
RunStatus = Literal["ok", "partial", "rate_limited", "failed"]


class GitHubError(RuntimeError):
    """Non-retryable or exhausted failure. Messages never contain credentials."""


class RateLimited(GitHubError):
    def __init__(self, wait_s: float) -> None:
        super().__init__(f"GitHub rate limit reached; reset in about {int(wait_s)}s")
        self.wait_s = wait_s


@dataclass(frozen=True)
class Reply:
    """A fully read, already-decoded HTTP response (bounded by MAX_RESPONSE_BYTES)."""

    status_code: int
    headers: httpx.Headers
    content: bytes


@dataclass(frozen=True)
class ConnectorLimits:
    timeout_s: float = 15.0
    max_retries: int = 3
    per_page: int = 100
    max_pages: int = 5
    max_issues: int = 200
    rate_limit_reserve: int = 5
    max_rate_limit_wait_s: float = 60.0
    title_max_chars: int = 300
    content_max_chars: int = 4000


@dataclass
class RunStats:
    requests: int = 0
    pages: int = 0
    items_seen: int = 0
    pull_requests_skipped: int = 0
    malformed_skipped: int = 0
    issues_normalized: int = 0
    not_modified: bool = False
    rate_limit_remaining: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class RunResult:
    mode: RunMode
    status: RunStatus
    drafts: list[RecordDraft] = field(default_factory=list)
    stats: RunStats = field(default_factory=RunStats)
    next_checkpoint: dict[str, Any] | None = None  # None => leave the stored checkpoint untouched
    complete: bool = False  # True only if the listing was exhausted (or the bootstrap scope met)
    stopped_by: str | None = None  # exhausted | capped | page_limit | rate_limited | failed
    error: str | None = None


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_github_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else None


def normalize_issue(
    item: object, source: GitHubRepoSource, limits: ConnectorLimits
) -> RecordDraft | Literal["pull_request", "malformed"]:
    """Convert one GitHub API issue object into a ``RecordDraft``.

    Returns a skip reason instead of raising, so one bad item never aborts a run.
    """
    if not isinstance(item, dict):
        return "malformed"
    if "pull_request" in item:
        return "pull_request"
    number = item.get("number")
    title = item.get("title")
    updated = parse_github_time(item.get("updated_at"))
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        return "malformed"
    if not isinstance(title, str) or not title.strip() or updated is None:
        return "malformed"
    # Rebuild the canonical URL and require the API to agree: a hostile or confused response
    # cannot make us store an arbitrary link.
    url = f"https://github.com/{source.repo}/issues/{number}"
    api_url = item.get("html_url")
    if not isinstance(api_url, str) or api_url.lower() != url.lower():
        return "malformed"

    # Bound the input before regex work, scrub, then apply the final cap.
    body = item.get("body")
    body = body if isinstance(body, str) else ""
    body_in = body[: limits.content_max_chars * 4]
    scrubbed_body, n_body = scrub_sensitive(clean_text(body_in, len(body_in) + 1)[0])
    scrubbed_title, n_title = scrub_sensitive(title[: limits.title_max_chars * 4])
    clean_title, _ = clean_text(scrubbed_title, limits.title_max_chars)
    content, truncated = clean_text(scrubbed_body, limits.content_max_chars)
    truncated = truncated or len(body) > len(body_in)
    if not clean_title:
        return "malformed"

    state = item.get("state") if item.get("state") in {"open", "closed"} else "unknown"
    labels: list[str] = []
    raw_labels = item.get("labels")
    for lab in raw_labels if isinstance(raw_labels, list) else []:
        name = lab.get("name") if isinstance(lab, dict) else lab
        if isinstance(name, str):
            cleaned, _ = clean_text(name, 50)
            if cleaned and cleaned not in labels:
                labels.append(cleaned)
        if len(labels) >= MAX_LABELS:
            break
    comments = item.get("comments")
    created = parse_github_time(item.get("created_at"))
    closed = parse_github_time(item.get("closed_at"))
    return RecordDraft(
        source_id=make_source_id(SourceType.GITHUB_ISSUE, source.repo, number),
        source_key=source.source_key,
        source_type=SourceType.GITHUB_ISSUE,
        source_url=url,
        title=clean_title,
        content=content,
        source_updated_at=updated,
        source_version=_iso(updated),
        corpus_id=source.corpus_id,
        repository_license_spdx=source.repository_license_spdx,
        repository_license_url=source.repository_license_url,
        attribution=source.attribution,
        extra={
            "repo": source.repo,
            "number": number,
            "state": state,
            "labels": sorted(labels),
            "comments": comments if isinstance(comments, int) and comments >= 0 else 0,
            "created_at": _iso(created) if created else None,
            "closed_at": _iso(closed) if closed else None,
            "content_truncated": truncated,
            "redactions": n_body + n_title,
        },
    )


def _next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        segs = part.split(";")
        if len(segs) >= 2 and any(s.strip() == 'rel="next"' for s in segs[1:]):
            return segs[0].strip().removeprefix("<").removesuffix(">")
    return None


class GitHubIssuesClient:
    def __init__(
        self,
        *,
        base_url: str,
        limits: ConnectorLimits,
        token: str | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._limits = limits
        self._sleep = sleep
        self._clock = clock
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": USER_AGENT,
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(
            headers=headers,
            timeout=httpx.Timeout(limits.timeout_s),
            transport=transport,
            follow_redirects=False,  # never forward credentials to another host
        )
        self.stats = RunStats()
        self.listing_exhausted = False
        self._remaining: int | None = None
        self._reset_at: float | None = None

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> GitHubIssuesClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------------------------------------------------------------- HTTP plumbing
    def _guard_url(self, url: str) -> None:
        # Only ever talk to the configured API host (also protects the token on Link follow).
        a, b = urlsplit(url), urlsplit(self._base)
        if (a.scheme, a.netloc) != (b.scheme, b.netloc):
            raise GitHubError("refusing to follow a URL outside the configured GitHub API host")

    def _wait_for_budget(self) -> None:
        if self._remaining is None or self._remaining > self._limits.rate_limit_reserve:
            return
        wait = max(0.0, (self._reset_at or self._clock()) - self._clock()) + 1.0
        self._sleep_or_raise(wait)

    def _sleep_or_raise(self, wait_s: float) -> None:
        if wait_s > self._limits.max_rate_limit_wait_s:
            raise RateLimited(wait_s)
        log.warning("waiting for GitHub rate limit", extra={"wait_s": round(wait_s, 1)})
        self._sleep(wait_s)
        self._remaining = None

    def _record_rate_headers(self, resp: Reply) -> None:
        try:
            if "x-ratelimit-remaining" in resp.headers:
                self._remaining = int(resp.headers["x-ratelimit-remaining"])
                self.stats.rate_limit_remaining = self._remaining
            if "x-ratelimit-reset" in resp.headers:
                self._reset_at = float(resp.headers["x-ratelimit-reset"])
        except ValueError:
            self._remaining = None

    def _request(
        self, url: str, params: dict[str, Any] | None = None, etag: str | None = None
    ) -> Reply:
        """GET with bounded retries. Returns the response (200 or 304 only)."""
        self._guard_url(url)
        attempt = 0
        while True:
            self._wait_for_budget()
            headers = {"If-None-Match": etag} if etag else {}
            self.stats.requests += 1
            try:
                with self._client.stream("GET", url, params=params, headers=headers) as resp:
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_RESPONSE_BYTES:
                            raise GitHubError("response exceeded the maximum allowed size")
                resp_full = Reply(resp.status_code, resp.headers, bytes(body))
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt >= self._limits.max_retries:
                    raise GitHubError(
                        f"network failure after retries: {type(exc).__name__}"
                    ) from None
                self._backoff(attempt)
                attempt += 1
                continue
            except httpx.HTTPError as exc:  # e.g. undecodable body: not retryable
                raise GitHubError(f"invalid HTTP response: {type(exc).__name__}") from None

            self._record_rate_headers(resp_full)
            status = resp_full.status_code
            if status in (200, 304):
                return resp_full
            if status in (403, 429):
                retry_after = resp_full.headers.get("retry-after")
                exhausted = self._remaining == 0
                if retry_after or exhausted or status == 429:
                    if retry_after and retry_after.isdigit():
                        wait = float(retry_after) + 1.0
                    else:
                        wait = max(0.0, (self._reset_at or self._clock()) - self._clock()) + 1.0
                    if attempt >= self._limits.max_retries:
                        raise RateLimited(wait)
                    self._sleep_or_raise(wait)
                    attempt += 1
                    continue
                raise GitHubError("GitHub denied the request (403) without a rate-limit signal")
            if status in (500, 502, 503, 504):
                if attempt >= self._limits.max_retries:
                    raise GitHubError(f"GitHub server error {status} after retries")
                self._backoff(attempt)
                attempt += 1
                continue
            if status in (301, 302, 307, 308):
                raise GitHubError(
                    f"repository moved or renamed (HTTP {status}); review the allowlist"
                )
            if status in (404, 410):
                # Never interpreted as a deletion in Phase 1: a transient/ambiguous 404 must not
                # tombstone anything (INVARIANTS: no mass deletion from incomplete evidence).
                raise GitHubError(f"GitHub returned {status} for {urlsplit(url).path}")
            raise GitHubError(f"unexpected GitHub status {status}")

    def _backoff(self, attempt: int) -> None:
        delay = min(2.0**attempt, 30.0) + random.uniform(0, 0.25)  # noqa: S311 - jitter only
        self._sleep(delay)

    # ---------------------------------------------------------------- API calls
    def verify_repository(self, source: GitHubRepoSource) -> None:
        resp = self._request(f"{self._base}/repos/{source.repo}")
        data = _json(resp)
        lic = data.get("license") if isinstance(data, dict) else None
        spdx = lic.get("spdx_id") if isinstance(lic, dict) else None
        if not isinstance(data, dict) or data.get("private") is not False:
            raise GitHubError(f"{source.repo} is not a public repository")
        if str(data.get("full_name", "")).lower() != source.repo:
            raise GitHubError(f"{source.repo}: API reports a different repository name")
        if spdx != source.repository_license_spdx:
            raise GitHubError(
                f"{source.repo}: repository license is {spdx!r}, allowlist expects "
                f"{source.repository_license_spdx!r}"
            )
        if data.get("has_issues") is False:
            raise GitHubError(f"{source.repo}: issues are disabled")

    def iter_pages(
        self, source: GitHubRepoSource, params: dict[str, Any], etag: str | None
    ) -> Iterator[tuple[list[Any], str | None]]:
        """Yield ``(items, etag_of_first_page)``; stops on 304 (yields nothing)."""
        self.listing_exhausted = False
        url: str | None = f"{self._base}/repos/{source.repo}/issues"
        page_params: dict[str, Any] | None = params
        first = True
        pages = 0
        while url and pages < self._limits.max_pages:
            resp = self._request(url, page_params, etag if first else None)
            if resp.status_code == 304:
                self.stats.not_modified = True
                return
            data = _json(resp)
            if not isinstance(data, list):
                raise GitHubError("unexpected issues payload (not a list)")
            pages += 1
            self.stats.pages += 1
            yield data, (resp.headers.get("etag") if first else None)
            first = False
            url = _next_link(resp.headers.get("link"))
            page_params = None  # the Link URL already carries the query string
        self.listing_exhausted = url is None


def _json(resp: Reply) -> Any:
    try:
        return json.loads(resp.content)
    except ValueError:
        raise GitHubError("GitHub returned invalid JSON") from None


def _etag_key(params: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]


def run_issues_sync(
    client: GitHubIssuesClient,
    source: GitHubRepoSource,
    limits: ConnectorLimits,
    checkpoint: dict[str, Any] | None,
) -> RunResult:
    """Fetch and normalize issues. Does not touch any datastore.

    Checkpoint contract (INVARIANTS: an incomplete listing, transient failure or rate limit
    leaves the committed checkpoint unchanged):

    * ``since`` is the **completed-listing watermark**. It only ever advances when a listing was
      read to its end without error (or a bootstrap scope was met, see below).
    * ``resume.after`` is a **bounded-continuation cursor**, written only when a run stopped
      *cleanly* at its own page/issue cap. The next run starts there (inclusive, so records
      sharing the cursor's timestamp are fetched again and deduplicated, never skipped) while
      ``since`` stays put. A scan that cannot move the cursor forward (more than the caps' worth
      of items share one timestamp) fails safely instead of repeating forever.
    * A rate-limited or failed run never produces a new checkpoint, even after pages were
      fetched: ``next_checkpoint`` stays ``None`` and the committed state is kept. The records
      it did fetch are still applied by the caller; replay is idempotent.

    Modes:

    * No checkpoint -> *bootstrap*: the **newest window** of issues (descending by update
      time), bounded by ``max_issues`` and ``max_pages``. This is a deliberate partial snapshot,
      not a full backfill: meeting the bound counts as scope met and sets ``since`` to the
      newest update seen, labelled with ``bootstrap.history_complete`` / ``oldest_updated_at``.
      Nothing is ever inferred from a record's absence from the window (no tombstones).
    * Checkpoint -> *incremental*: ascending from ``resume.after`` if present, else ``since``.
    """
    mode: RunMode = "incremental" if checkpoint and checkpoint.get("since") else "bootstrap"
    result = RunResult(mode=mode, status="ok", stats=client.stats)
    stats = client.stats
    try:
        client.verify_repository(source)
    except RateLimited as exc:
        result.status, result.error = "rate_limited", str(exc)
        return result
    except GitHubError as exc:
        result.status, result.error = "failed", str(exc)
        return result

    since_raw = checkpoint["since"] if mode == "incremental" and checkpoint else None
    since = parse_github_time(since_raw)
    resume_raw = ((checkpoint or {}).get("resume") or {}).get("after")
    resume_after = parse_github_time(resume_raw)
    if since_raw is not None and since is None:
        result.status, result.error = "failed", "stored checkpoint is not a valid timestamp"
        return result
    # Replay overlap (mutable pagination): GitHub pages by position, and an issue updated while we
    # page moves to the end of an ascending listing, shifting later items one position EARLIER, so
    # one can slip across a page boundary we already passed in this run. Its update time lies in
    # [previous watermark, this run's watermark]. So every run starts from the *previous* run's
    # watermark (`replay_from`), not from the one it produced: a skipped item is listed again by
    # the next run (duplicates are idempotent). A residual risk remains if the same boundary is
    # hit in two consecutive runs; exact paging would need keyset pagination.
    replay_raw = (checkpoint or {}).get("replay_from")
    replay = parse_github_time(replay_raw)
    if replay_raw is not None and (replay is None or (since and replay > since)):
        result.status, result.error = "failed", "stored replay cursor is invalid"
        return result
    floor = replay or since
    if resume_raw is not None and (resume_after is None or (floor and resume_after < floor)):
        result.status, result.error = "failed", "stored resume cursor is invalid"
        return result
    start = resume_after or floor  # where this run's ascending listing begins (inclusive)

    params: dict[str, Any] = {"state": "all", "sort": "updated", "per_page": limits.per_page}
    if mode == "bootstrap":
        params["direction"] = "desc"
    else:
        assert start is not None
        params.update(direction="asc", since=_iso(start))
    # The stored ETag is only reused for an identical request (same `since`). It is saved only
    # after a *complete* run, when `since` is the newest item seen, so the page-1 listing holds
    # just the boundary item(s) and any later change alters page 1. A 304 is therefore safe.
    key = _etag_key(params)
    stored_etag = (checkpoint or {}).get("etag") or {}
    etag = stored_etag.get("value") if stored_etag.get("key") == key else None

    frontier: datetime | None = None  # max updated_at over fully handled items (incl. PRs)
    newest: datetime | None = None  # first item of a descending listing
    oldest: datetime | None = None  # last item of a descending listing
    first_etag: str | None = None
    blocked: datetime | None = None  # update time of the first issue refused by the issue cap
    stop: Literal["exhausted", "capped", "page_limit", "rate_limited", "failed"] = "exhausted"
    try:
        for items, page_etag in client.iter_pages(source, params, etag):
            first_etag = first_etag or page_etag
            for item in items:
                stats.items_seen += 1
                outcome = normalize_issue(item, source, limits)
                if outcome == "pull_request":
                    stats.pull_requests_skipped += 1
                elif outcome == "malformed":
                    stats.malformed_skipped += 1
                elif stats.issues_normalized >= limits.max_issues:
                    stop = "capped"
                    blocked = parse_github_time(item.get("updated_at"))
                    break
                else:
                    result.drafts.append(outcome)
                    stats.issues_normalized += 1
                ts = parse_github_time(item.get("updated_at")) if isinstance(item, dict) else None
                if ts is not None:
                    frontier = max(frontier, ts) if frontier else ts
                    newest = newest or ts
                    oldest = min(oldest, ts) if oldest else ts
            if stop == "capped":
                break
        else:
            if not client.listing_exhausted:
                stop = "page_limit"
    except RateLimited as exc:
        stop, result.error = "rate_limited", str(exc)
    except GitHubError as exc:
        stop, result.error = "failed", str(exc)

    if stats.not_modified:
        result.complete = True  # nothing changed since the stored checkpoint; leave it untouched
        return result

    result.stopped_by = stop
    if stop in {"rate_limited", "failed"}:
        # Committed checkpoint untouched, whatever was fetched before the failure.
        result.status = stop
        return result

    if mode == "bootstrap":
        result.complete = True  # the bounded newest-window scope was met
        if newest is not None:
            result.next_checkpoint = _checkpoint(newest, key, None)
            result.next_checkpoint["bootstrap"] = {
                "scope": "newest_window",
                "stopped_by": stop,
                "history_complete": stop == "exhausted",
                "oldest_updated_at": _iso(oldest) if oldest else None,
            }
        return result

    assert since is not None and start is not None
    if stop == "exhausted":
        result.complete = True
        new_since = max(frontier, start, since) if frontier else max(start, since)
        result.next_checkpoint = _checkpoint(new_since, key, first_etag)
        result.next_checkpoint["replay_from"] = _iso(since)  # previous watermark: replayed next run
        if "bootstrap" in (checkpoint or {}):  # keep how far back the corpus reaches
            result.next_checkpoint["bootstrap"] = (checkpoint or {})["bootstrap"]
        return result

    # Clean stop at our own cap (page_limit / capped): keep the watermark, move the cursor.
    # Ascending listing: everything strictly before the first refused issue was handled, so the
    # cursor may move up to that issue's timestamp (inclusive resume re-fetches its equal-time
    # siblings). After a page limit the next item is unknown, so the cursor is the last handled.
    cursor = max(frontier, blocked) if frontier and blocked else frontier
    if cursor is None or cursor <= start:
        result.status = "failed"
        result.error = (
            "bounded scan cannot make progress (more items share one update timestamp than "
            "the page/issue limits allow); raise CONTEXTFORGE_GITHUB_MAX_PAGES_PER_RUN / "
            "CONTEXTFORGE_GITHUB_MAX_ISSUES_PER_RUN. Checkpoint left unchanged."
        )
        return result
    result.status = "partial"
    result.next_checkpoint = {"since": _iso(since), "resume": {"after": _iso(cursor)}}
    if replay_raw is not None:
        result.next_checkpoint["replay_from"] = replay_raw
    if "bootstrap" in (checkpoint or {}):
        result.next_checkpoint["bootstrap"] = (checkpoint or {})["bootstrap"]
    return result


def _checkpoint(since: datetime, etag_key: str, etag: str | None) -> dict[str, Any]:
    cp: dict[str, Any] = {"since": _iso(since)}
    if etag:
        cp["etag"] = {"key": etag_key, "value": etag}
    return cp
