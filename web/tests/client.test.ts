import { afterEach, describe, expect, it, vi } from "vitest";
import { contextPublic, contextSandbox, getReady, searchPublic, searchSandbox } from "@/lib/client";
import { TOKEN, contextResponse, errorBody, readyResponse, searchResponse } from "./fixtures/data";

const params = { q: "x", mode: "hybrid" as const, unit: "section" as const, limit: 10, offset: 0, allowDegraded: false };
afterEach(() => vi.unstubAllGlobals());

function reply(status: number, body: unknown) {
  const f = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", f);
  return f;
}

describe("client", () => {
  it("parses a valid response and sends no-store same-origin requests", async () => {
    const f = reply(200, searchResponse());
    const r = await searchPublic(params);
    expect(r.ok && r.data.results.length).toBe(3);
    expect(f.mock.calls[0]![1]).toMatchObject({ cache: "no-store", credentials: "same-origin" });
  });
  it.each([
    [401, "unauthenticated", "auth"], [503, "search_unavailable", "authority_unavailable"], [503, "semantic_unavailable", "semantic_unavailable"],
    [429, "too_many_requests", "rate_limited"], [504, "search_timeout", "timeout"], [422, "invalid_request", "invalid"], [404, "sandbox_disabled", "disabled"],
    [502, "backend_unreachable", "unreachable"], [500, "internal_error", "server"],
  ])("classifies %i %s as %s", async (status, code, kind) => {
    reply(status, errorBody(code));
    const r = await searchPublic(params);
    expect(r).toMatchObject({ ok: false, failure: { kind, status, code } });
  });
  it("authority failure and semantic degradation are different kinds", async () => {
    reply(503, errorBody("search_unavailable"));
    const a = await searchPublic(params);
    reply(503, errorBody("semantic_unavailable"));
    const b = await searchPublic(params);
    expect(a.ok === false && b.ok === false && a.failure.kind !== b.failure.kind).toBe(true);
  });
  it("treats a contract mismatch, non-JSON and a non-envelope error as bad_response", async () => {
    reply(200, { ...searchResponse(), schema_version: "search/1" });
    expect(await searchPublic(params)).toMatchObject({ ok: false, failure: { kind: "bad_response" } });
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>", { status: 200 })));
    expect(await searchPublic(params)).toMatchObject({ ok: false, failure: { kind: "bad_response" } });
    reply(500, { detail: "boom" });
    expect(await searchPublic(params)).toMatchObject({ ok: false, failure: { kind: "bad_response" } });
  });
  it("reports network failures and aborts distinctly", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("failed to fetch"); }));
    expect(await searchPublic(params)).toMatchObject({ ok: false, failure: { kind: "network" } });
    vi.stubGlobal("fetch", vi.fn(async () => { throw new DOMException("x", "AbortError"); }));
    expect(await searchPublic(params)).toMatchObject({ ok: false, failure: { kind: "aborted" } });
  });
  it("sends the sandbox token only in a header, never in the URL or body", async () => {
    const f = reply(200, searchResponse({ scope: "sandbox" }));
    await searchSandbox(TOKEN, { ...params, repo: "a/b", sourceType: "doc_section" });
    const [url, init] = f.mock.calls[0]! as unknown as [string, RequestInit];
    expect(url).not.toContain(TOKEN);
    expect(url).not.toContain("repo="); // public-only filters are not sent to the sandbox route
    expect((init.headers as Record<string, string>)["x-cf-demo-token"]).toBe(TOKEN);
    const g = reply(200, contextResponse({ scope: "sandbox" }));
    await contextSandbox(TOKEN, { query: "q", mode: "hybrid", max_items: 5, token_budget: 2000, allow_degraded: false });
    const init2 = g.mock.calls[0]![1] as RequestInit;
    expect(String(init2.body)).not.toContain(TOKEN);
    expect((init2.headers as Record<string, string>)["x-cf-demo-token"]).toBe(TOKEN);
  });
  it("context and readiness: a 503 readiness document is data, not an error", async () => {
    reply(200, contextResponse());
    expect((await contextPublic({ query: "q", mode: "bm25", max_items: 1, token_budget: 64, allow_degraded: false })).ok).toBe(true);
    reply(503, { ...readyResponse, status: "not_ready" });
    expect(await getReady()).toMatchObject({ ok: true, data: { status: "not_ready" } });
  });
});
