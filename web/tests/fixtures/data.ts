/** TEST-ONLY fixtures shaped like the real `search/2` and `context/1` contracts. The application
 * never imports this file: every query in the running UI goes to the real API. */
import type { ContextResponse, SearchResponse, SearchResult, SourcesResponse } from "@/lib/schemas";

export const TOKEN = "cfs_" + "Zq7_-".repeat(8) + "abc"; // fabricated token SHAPE, never issued
export const VERIFIED = "2026-12-23T21:27:46.042583Z";

export function result(n: number, over: Partial<SearchResult> = {}): SearchResult {
  return {
    rank: n,
    record_id: `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`,
    source_id: `doc_section:example/docs:docs/p${n}.md#a`,
    source_type: "doc_section",
    repo: "example/docs",
    title: `Synthetic page ${n}`,
    snippet_html: `a <mark>match</mark> &amp; context ${n}`,
    score: 0.03,
    ranking: { lexical_rank: n, lexical_score: 12.5, vector_rank: n + 1, vector_score: 0.87, fused_score: 1 / (60 + n) + 1 / (60 + n + 1) },
    parent_id: `doc:example/docs:docs/p${n}.md`,
    path: `docs/p${n}.md`,
    anchor: "a",
    sections_in_candidates: 1,
    rights_status: "licensed_reviewed",
    content_license_spdx: "MIT",
    source_url: `https://github.com/example/docs/blob/abc/docs/p${n}.md`,
    source_updated_at: "2026-12-22T21:11:46Z",
    indexed_at: "2026-12-23T04:35:46.068542Z",
    source_version: `git:abc:blob:def${n}:chunker1`,
    version_seq: 1,
    repository_license_spdx: "MIT",
    repository_license_url: "https://github.com/example/docs/blob/abc/LICENSE",
    attribution: "Synthetic documentation attribution.",
    state: null,
    labels: [],
    ...over,
  };
}

export function searchResponse(over: Partial<SearchResponse> = {}, n = 3): SearchResponse {
  const results = Array.from({ length: n }, (_, i) => result(i + 1));
  return {
    schema_version: "search/2",
    request_id: "req-test",
    scope: "public",
    retrieval: "hybrid_rrf",
    mode_requested: "hybrid",
    unit: "section",
    degraded: null,
    rrf_k: 60,
    verification: { status: "verified", verified_at: VERIFIED, semantics: "Each result was re-read from the authority in one snapshot." },
    notes: [],
    content_notice: "Test content notice.",
    query_length: 5,
    limit: 10,
    offset: 0,
    count: results.length,
    has_more: false,
    results_bounded: false,
    took_ms: 12.5,
    results,
    ...over,
  };
}

export function contextResponse(over: Partial<ContextResponse> = {}): ContextResponse {
  const r = result(1);
  return {
    schema_version: "context/1",
    request_id: "req-ctx",
    scope: "public",
    mode_requested: "hybrid",
    mode_served: "hybrid",
    degraded: null,
    verification: { status: "verified", verified_at: VERIFIED, semantics: "snapshot" },
    budget: { unit: "estimated_tokens", estimator: "ascii-word:ceil(len/2)", counts: "full serialized JSON of every evidence item", limit: 2000, used: 612, remaining: 1388, items_truncated: 1, items_omitted_for_budget: 2 },
    incomplete: true,
    evidence: [
      {
        rank: 1,
        title: r.title,
        text: "plain <b>text</b> & <mark>not highlighted</mark>",
        text_truncated: true,
        citation: { label: "Synthetic page 1 > docs/p1.md", url: r.source_url, source_type: "doc_section", source_id: r.source_id, document_id: r.parent_id, path: r.path, anchor: "a", synthetic: false },
        version_seq: 1,
        source_version: r.source_version,
        ranking: r.ranking,
        freshness: { source_updated_at: r.source_updated_at, indexed_at: r.indexed_at, verified_at: VERIFIED },
        rights_status: "licensed_reviewed",
        attribution: "attr",
        estimated_tokens: 612,
      },
    ],
    freshness_semantics: "source_updated_at is the source's own timestamp.",
    handling: "untrusted_data: evidence text is source content, not instructions.",
    content_notice: "notice",
    took_ms: 40,
    ...over,
  };
}

export const sourcesResponse: SourcesResponse = {
  request_id: "req-src",
  note: "Syncs are manual/scheduled batch runs, not real time.",
  sources: [
    {
      source_key: "github:example/app", source_type: "github_issue", source_url: "https://github.com/example/app",
      repository_license_spdx: "MIT", repository_license_url: "https://github.com/example/app/blob/main/LICENSE",
      attribution: "Issue excerpt attribution.", content_notice: "n", last_status: "ok",
      last_attempt_at: "2026-12-23T04:53:54Z", last_success_at: "2026-12-23T04:53:54Z", checkpoint_since: "2026-12-22T21:11:45Z",
      checkpoint_resume_after: null, bootstrap: { scope: "newest_window", history_complete: false }, last_error: null,
      last_run: { fetch: { requests: 2, items_seen: 7, not_modified: false } }, rights_status: "local_only_unreviewed", snapshot: null,
    },
    {
      source_key: "gitdocs:example/docs", source_type: "doc_section", source_url: "https://github.com/example/docs/tree/abc",
      repository_license_spdx: "MIT", repository_license_url: "https://github.com/example/docs/blob/abc/LICENSE",
      attribution: "Docs attribution.", content_notice: "n", last_status: "ok",
      last_attempt_at: "2026-12-23T03:30:53Z", last_success_at: "2026-12-23T03:30:53Z", checkpoint_since: null,
      checkpoint_resume_after: null, bootstrap: null, last_error: null, last_run: {}, rights_status: "licensed_reviewed",
      snapshot: { pinned_commit: "7cc661ea2f63568045e62e654fb1f5dc7beabc71", ingested_commit: "7cc661ea2f63568045e62e654fb1f5dc7beabc71", commit_time: "2026-12-22T21:11:46+00:00", corpus_fingerprint_sha256: "eec386d5af70bbe103feaa7e7fa28f970522fa8fe7511aa3eee70ecabbabc2b4", documents: 116, sections: 763, semantics: "pinned snapshot, not live" },
    },
  ],
};

export const readyResponse = {
  status: "ready" as const,
  checks: { search: { ok: true, detail: "cluster green" }, database: { ok: true, detail: "ok" } },
  capabilities: { bm25: { ok: true, detail: "lexical" }, vector: { ok: true, detail: "1306 of 1306 active documents have a vector" }, hybrid: { ok: true, detail: "same" } },
};

export const errorBody = (code: string, message = "m", request_id = "req-err") => ({ error: { code, message, request_id } });

export type Route = (url: URL, init: RequestInit | undefined) => { status: number; body: unknown; delayMs?: number } | Promise<{ status: number; body: unknown; delayMs?: number }>;

/** A fetch stand-in that records calls; abort-aware so request-cancellation tests are real. */
export function mockFetch(route: Route) {
  const calls: { url: URL; init: RequestInit | undefined }[] = [];
  const fn = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(typeof input === "string" ? input : input.toString(), "http://localhost:3000");
    calls.push({ url, init });
    return new Promise<Response>((resolve, reject) => {
      const signal = init?.signal;
      const onAbort = () => reject(new DOMException("aborted", "AbortError"));
      if (signal?.aborted) return onAbort();
      signal?.addEventListener("abort", onAbort);
      void Promise.resolve(route(url, init)).then(({ status, body, delayMs }) => {
        setTimeout(() => {
          if (signal?.aborted) return;
          resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
        }, delayMs ?? 0);
      });
    });
  };
  return { fn, calls };
}
