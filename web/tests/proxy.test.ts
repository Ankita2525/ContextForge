import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GET as configGET } from "@/app/api/cf/config/route";
import { POST as contextPOST } from "@/app/api/cf/context/route";
import { GET as readyGET } from "@/app/api/cf/ready/route";
import { POST as sbContextPOST } from "@/app/api/cf/sandbox/context/route";
import { GET as sbSearchGET } from "@/app/api/cf/sandbox/search/route";
import { GET as searchGET } from "@/app/api/cf/search/route";
import { GET as sourcesGET } from "@/app/api/cf/sources/route";
import { ConfigError, serverConfig } from "@/lib/server/config";
import { TOKEN, contextResponse, errorBody, readyResponse, searchResponse, sourcesResponse } from "./fixtures/data";

const ENV_KEYS = ["CONTEXTFORGE_API_BASE", "CONTEXTFORGE_WEB_SANDBOX", "CONTEXTFORGE_WEB_PROFILE", "CONTEXTFORGE_WEB_ALLOW_REMOTE_API", "CONTEXTFORGE_WEB_TIMEOUT_MS"];
const saved: Record<string, string | undefined> = {};

type Up = { status?: number; body?: unknown; raw?: string; throws?: Error; headers?: Record<string, string> };
let upstream: Up = {};
let fetchSpy: ReturnType<typeof vi.fn>;

function get(path: string, init: RequestInit & { host?: string } = {}) {
  const { host, ...rest } = init;
  return new Request(`http://127.0.0.1:3000${path}`, { ...rest, headers: { host: host ?? "127.0.0.1:3000", ...(rest.headers as Record<string, string>) } });
}
function post(path: string, body: unknown, headers: Record<string, string> = {}) {
  return new Request(`http://127.0.0.1:3000${path}`, {
    method: "POST",
    headers: { host: "127.0.0.1:3000", "content-type": "application/json", ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
}

beforeEach(() => {
  for (const k of ENV_KEYS) saved[k] = process.env[k];
  for (const k of ENV_KEYS) delete process.env[k];
  upstream = { status: 200, body: searchResponse() };
  fetchSpy = vi.fn(async () => {
    if (upstream.throws) throw upstream.throws;
    return new Response(upstream.raw ?? JSON.stringify(upstream.body), { status: upstream.status ?? 200, headers: { "content-type": "application/json", "set-cookie": "leak=1", ...upstream.headers } });
  });
  vi.stubGlobal("fetch", fetchSpy);
});
afterEach(() => {
  for (const k of ENV_KEYS) {
    if (saved[k] === undefined) delete process.env[k];
    else process.env[k] = saved[k];
  }
  vi.unstubAllGlobals();
});

const upstreamUrl = () => new URL(String(fetchSpy.mock.calls[0]![0]));
const upstreamInit = () => fetchSpy.mock.calls[0]![1] as RequestInit;

describe("public search proxy", () => {
  it("forwards only allowlisted, validated parameters to the fixed upstream path", async () => {
    const res = await searchGET(get("/api/cf/search?q=%20dependency%20injection%20&mode=hybrid&unit=document&limit=10&offset=20&repo=fastapi/fastapi&state=open&source_type=doc_section&allow_degraded=true&corpus_id=evil&tenant=x&path=/v1/sandbox/search"));
    expect(res.status).toBe(200);
    const u = upstreamUrl();
    expect(u.origin).toBe("http://127.0.0.1:8000");
    expect(u.pathname).toBe("/v1/public/search");
    expect([...u.searchParams.keys()].sort()).toEqual(["allow_degraded", "limit", "mode", "offset", "q", "repo", "source_type", "state", "unit"]);
    expect(u.searchParams.get("q")).toBe("dependency injection");
    expect(upstreamInit()).toMatchObject({ method: "GET", cache: "no-store", redirect: "error" });
    expect((upstreamInit().headers as Record<string, string>).authorization).toBeUndefined();
  });

  it.each([
    ["empty q", "q="], ["missing q", "mode=bm25"], ["q too long", `q=${"x".repeat(257)}`], ["bad mode", "q=x&mode=bm25_ident"],
    ["bad unit", "q=x&unit=page"], ["limit too big", "q=x&limit=51"], ["window overflow", "q=x&limit=50&offset=60"], ["non-numeric", "q=x&limit=abc"],
    ["negative", "q=x&offset=-1"], ["bad repo", "q=x&repo=../../etc/passwd"], ["bad state", "q=x&state=deleted"], ["bad type", "q=x&source_type=sandbox_doc"], ["bad degraded", "q=x&allow_degraded=1"],
  ])("rejects %s without calling the API", async (_n, qs) => {
    const res = await searchGET(get(`/api/cf/search?${qs}`));
    expect(res.status).toBe(400);
    expect((await res.json()).error.code).toBe("rejected_input");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("preserves known status/code semantics but replaces free text and preserves only UUID4 request IDs", async () => {
    const id = "123456789abc4def8123456789abcdef";
    for (const [status, code, message] of [
      [401, "unauthenticated", "authentication required"],
      [413, "payload_too_large", "request body too large"],
      [422, "invalid_request", "invalid request parameters"],
      [429, "too_many_requests", "too many concurrent searches"],
      [500, "internal_error", "internal error"],
      [503, "search_unavailable", "search is temporarily unavailable"],
      [503, "unavailable", "service is temporarily unavailable"],
      [503, "semantic_unavailable", "semantic search is unavailable; retry with keyword mode or opt in to labelled fallback"],
      [504, "search_timeout", "search timed out"],
    ] as const) {
      fetchSpy.mockClear();
      upstream = { status, body: errorBody(code, "PRIVATE_QUERY_CANARY " + TOKEN, id) };
      const res = await searchGET(get("/api/cf/search?q=x"));
      expect(res.status).toBe(status);
      expect(await res.json()).toEqual({ error: { code, message, request_id: id } });
    }
  });

  it("replaces untrusted request IDs and unknown or status-mismatched codes without reflecting canaries", async () => {
    upstream = { status: 503, body: errorBody("search_unavailable", TOKEN, "QUERY_CANARY_" + TOKEN) };
    const res = await searchGET(get("/api/cf/search?q=x"));
    const env = await res.json();
    expect(res.status).toBe(503);
    expect(env.error.request_id).toMatch(/^[0-9a-f]{32}$/);
    expect(JSON.stringify(env)).not.toMatch(/QUERY_CANARY|cfs_/);
    for (const [status, code] of [[503, "secret_canary"], [500, "semantic_unavailable"], [503, "__proto__"], [503, "toString"]] as const) {
      upstream = { status, body: errorBody(code, TOKEN, TOKEN) };
      const rejected = await searchGET(get("/api/cf/search?q=x"));
      expect(rejected.status).toBe(502);
      expect(await rejected.json()).toMatchObject({ error: { code: "bad_gateway" } });
    }
  });

  it("replaces unexpected upstream statuses, non-JSON and non-envelope bodies with generic errors", async () => {
    upstream = { status: 302, body: {} };
    expect((await searchGET(get("/api/cf/search?q=x"))).status).toBe(502);
    upstream = { status: 200, raw: "<html>oops secret-path /Users/x</html>" };
    const html = await searchGET(get("/api/cf/search?q=x"));
    expect(html.status).toBe(502);
    expect(await html.text()).not.toContain("secret-path");
    upstream = { status: 500, body: { detail: "Traceback (most recent call last): password=hunter2" } };
    const t = await searchGET(get("/api/cf/search?q=x"));
    expect(t.status).toBe(502);
    expect(await t.text()).not.toContain("hunter2");
  });

  it("maps timeouts and connection failures to generic codes with no exception text", async () => {
    upstream = { throws: Object.assign(new Error("connect ECONNREFUSED 127.0.0.1:8000 postgresql://u:pw@h"), { name: "Error" }) };
    const down = await searchGET(get("/api/cf/search?q=x"));
    expect(down.status).toBe(502);
    const text = await down.text();
    expect(text).toContain("backend_unreachable");
    expect(text).not.toMatch(/ECONNREFUSED|pw@|127\.0\.0\.1/);
    upstream = { throws: Object.assign(new Error("The operation timed out"), { name: "TimeoutError" }) };
    expect((await searchGET(get("/api/cf/search?q=x"))).status).toBe(504);
    expect(upstreamInit().signal).toBeInstanceOf(AbortSignal);
  });

  it("never caches, never returns upstream headers, and sets safe headers", async () => {
    const res = await searchGET(get("/api/cf/search?q=x"));
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("set-cookie")).toBeNull();
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(res.headers.get("content-type")).toContain("application/json");
  });

  it("refuses an oversized upstream response", async () => {
    upstream = { raw: JSON.stringify({ pad: "x".repeat(2.2 * 1024 * 1024) }) };
    expect((await searchGET(get("/api/cf/search?q=x"))).status).toBe(502);
  });

  it("cancels an oversized streamed response before EOF even if the declared length is small", async () => {
    const cancel = vi.fn(() => new Promise<void>(() => {}));
    const stream = new ReadableStream<Uint8Array>({
      start(c) { c.enqueue(new Uint8Array(1024 * 1024)); c.enqueue(new Uint8Array(1024 * 1024 + 1)); },
      cancel,
    });
    fetchSpy.mockResolvedValueOnce(new Response(stream, { headers: { "content-length": "10" } }));
    const res = await searchGET(get("/api/cf/search?q=x"));
    expect(res.status).toBe(502);
    expect(await res.json()).toMatchObject({ error: { message: "the API response was too large" } });
    expect(cancel).toHaveBeenCalledOnce();
  });

  it("distinguishes a stalled response body from oversized and broken streams", async () => {
    process.env.CONTEXTFORGE_WEB_TIMEOUT_MS = "1000";
    const cancel = vi.fn();
    fetchSpy.mockResolvedValueOnce(new Response(new ReadableStream<Uint8Array>({
      start(c) { c.enqueue(new TextEncoder().encode("{")); },
      cancel,
    })));
    const stalled = await searchGET(get("/api/cf/search?q=x"));
    expect(stalled.status).toBe(504);
    expect(await stalled.json()).toMatchObject({ error: { code: "proxy_timeout" } });
    expect(cancel).toHaveBeenCalledOnce();
    fetchSpy.mockResolvedValueOnce(new Response(new ReadableStream<Uint8Array>({
      start(c) { c.error(new Error("PRIVATE_QUERY_CANARY " + TOKEN)); },
    })));
    const broken = await searchGET(get("/api/cf/search?q=x"));
    expect(broken.status).toBe(502);
    expect(await broken.json()).toMatchObject({ error: { message: "the API response could not be read" } });
  });

  it("does not log query text or tokens (the proxy never writes to the console)", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => undefined));
    await searchGET(get("/api/cf/search?q=PRIVATE_QUERY_CANARY"));
    upstream = { throws: new Error("PRIVATE_QUERY_CANARY") };
    await searchGET(get("/api/cf/search?q=PRIVATE_QUERY_CANARY"));
    for (const s of spies) expect(s).not.toHaveBeenCalled();
  });
});

describe("origin and host guard", () => {
  it.each([["foreign Host header", { host: "evil.example" }], ["foreign Origin", { headers: { origin: "http://evil.example" } }], ["null Origin", { headers: { origin: "null" } }], ["cross-site fetch", { headers: { "sec-fetch-site": "cross-site" } }]])("403 on %s", async (_n, init) => {
    const res = await searchGET(get("/api/cf/search?q=x", init as RequestInit & { host?: string }));
    expect(res.status).toBe(403);
    expect(fetchSpy).not.toHaveBeenCalled();
  });
  it.each([
    { host: "localhost:0" }, { host: "localhost:65536" }, { host: "localhost:3000:80" },
    { host: "localhost@evil.example" }, { host: "localhost:xyz" }, { host: "[::1" },
    { host: "localhost,evil.example" }, { host: "127.1:3000" },
    { origin: "https://127.0.0.1:3000" }, { origin: "http://127.0.0.1:3001" },
    { origin: "http://127.0.0.1:3000/path" }, { origin: "http://user@127.0.0.1:3000" },
    { origin: "http://127.0.0.1:3000 http://evil.example" },
    { host: "evil.example", "x-forwarded-host": "127.0.0.1:3000" },
    { origin: "https://127.0.0.1:3000", "x-forwarded-proto": "https" },
  ])("rejects scheme/port differences and malformed or forwarded headers %j", async (headers) => {
    const res = await searchGET(get("/api/cf/search?q=x", { headers: Object.fromEntries(Object.entries(headers).filter(([, v]) => typeof v === "string")) }));
    expect(res.status).toBe(403);
    expect(fetchSpy).not.toHaveBeenCalled();
  });
  it("accepts same-origin and localhost", async () => {
    expect((await searchGET(get("/api/cf/search?q=x", { headers: { origin: "http://127.0.0.1:3000" } }))).status).toBe(200);
    expect((await searchGET(get("/api/cf/search?q=x", { host: "localhost:3000" }))).status).toBe(200);
    expect((await searchGET(get("/api/cf/search?q=x", { host: "[::1]:3000", headers: { origin: "http://[::1]:3000" } }))).status).toBe(200);
  });
});

describe("context proxy", () => {
  const ok = { query: "validation", mode: "hybrid", max_items: 5, token_budget: 2000, allow_degraded: false };
  beforeEach(() => { upstream = { status: 200, body: contextResponse() }; });

  it("forwards a validated body with defaults filled in", async () => {
    const res = await contextPOST(post("/api/cf/context", { query: "validation" }));
    expect(res.status).toBe(200);
    expect(upstreamUrl().pathname).toBe("/v1/public/context");
    expect(JSON.parse(String(upstreamInit().body))).toEqual(ok);
  });
  it.each([
    ["forged tenant", { ...ok, tenant_id: "acme-eng" }], ["forged corpus", { ...ok, corpus_id: "public" }], ["forged groups", { ...ok, groups: ["admin"] }],
    ["empty query", { ...ok, query: " " }], ["budget low", { ...ok, token_budget: 63 }], ["budget high", { ...ok, token_budget: 8001 }],
    ["items zero", { ...ok, max_items: 0 }], ["items high", { ...ok, max_items: 21 }], ["float items", { ...ok, max_items: 2.5 }], ["bad mode", { ...ok, mode: "x" }], ["string flag", { ...ok, allow_degraded: "yes" }],
    ["array body", [1]], ["null body", null],
  ])("rejects %s without calling the API", async (_n, body) => {
    const res = await contextPOST(post("/api/cf/context", body as never));
    expect(res.status).toBe(400);
    expect(fetchSpy).not.toHaveBeenCalled();
  });
  it("rejects bad JSON, wrong content type and oversized bodies", async () => {
    expect((await contextPOST(post("/api/cf/context", "{nope"))).status).toBe(400);
    const wrong = new Request("http://127.0.0.1:3000/api/cf/context", { method: "POST", headers: { host: "127.0.0.1:3000", "content-type": "text/plain" }, body: JSON.stringify(ok) });
    expect((await contextPOST(wrong)).status).toBe(400);
    expect((await contextPOST(post("/api/cf/context", { ...ok, query: "x".repeat(5000) }))).status).toBe(413);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  function streamRequest(stream: ReadableStream<Uint8Array>, headers: Record<string, string> = {}, signal?: AbortSignal) {
    return new Request("http://127.0.0.1:3000/api/cf/context", {
      method: "POST", headers: { host: "127.0.0.1:3000", "content-type": "application/json", ...headers },
      body: stream, duplex: "half", signal,
    } as RequestInit & { duplex: "half" });
  }

  it.each([{}, { "content-length": "10" }])("rejects overflow while the stream is still open (%j)", async (headers) => {
    const cancel = vi.fn(() => new Promise<void>(() => {}));
    const stream = new ReadableStream<Uint8Array>({
      start(c) { c.enqueue(new Uint8Array(4096)); c.enqueue(new Uint8Array(1)); },
      cancel,
    });
    const res = await contextPOST(streamRequest(stream, headers as Record<string, string>));
    expect(res.status).toBe(413);
    expect(cancel).toHaveBeenCalledOnce();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("rejects declared oversize without reading a chunk", async () => {
    const cancel = vi.fn();
    const pull = vi.fn();
    const stream = new ReadableStream<Uint8Array>({ pull, cancel }, { highWaterMark: 0 });
    const res = await contextPOST(streamRequest(stream, { "content-length": "4097" }));
    expect(res.status).toBe(413);
    expect(pull).not.toHaveBeenCalled();
    expect(cancel).toHaveBeenCalledOnce();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("counts bytes, decodes multibyte characters across chunks, and rejects invalid UTF-8", async () => {
    const bytes = new TextEncoder().encode(JSON.stringify({ query: "検索 🔎" }));
    const stream = new ReadableStream<Uint8Array>({ start(c) { for (const b of bytes) c.enqueue(Uint8Array.of(b)); c.close(); } });
    expect((await contextPOST(streamRequest(stream))).status).toBe(200);
    expect(JSON.parse(String(upstreamInit().body)).query).toBe("検索 🔎");
    fetchSpy.mockClear();
    const invalid = new ReadableStream<Uint8Array>({ start(c) { c.enqueue(Uint8Array.of(0xff)); c.close(); } });
    expect((await contextPOST(streamRequest(invalid))).status).toBe(400);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("rejects an oversized multibyte body by byte length, not character count", async () => {
    const text = JSON.stringify({ query: "界".repeat(1500) });
    expect(text.length).toBeLessThan(4096);
    expect((await contextPOST(post("/api/cf/context", text))).status).toBe(413);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("times out a stalled request body and cancels its stream", async () => {
    vi.useFakeTimers();
    try {
      const cancel = vi.fn();
      const stream = new ReadableStream<Uint8Array>({ start(c) { c.enqueue(new TextEncoder().encode("{")); }, cancel });
      const pending = contextPOST(streamRequest(stream));
      await vi.advanceTimersByTimeAsync(5001);
      const res = await pending;
      expect(res.status).toBe(408);
      expect(cancel).toHaveBeenCalledOnce();
      expect(fetchSpy).not.toHaveBeenCalled();
    } finally { vi.useRealTimers(); }
  });

  it("handles an aborted or failed body read generically, without making an upstream request", async () => {
    const ctrl = new AbortController();
    const cancel = vi.fn();
    const pending = contextPOST(streamRequest(new ReadableStream<Uint8Array>({ cancel }), {}, ctrl.signal));
    ctrl.abort(new Error("PRIVATE_QUERY_CANARY"));
    const aborted = await pending;
    expect(aborted.status).toBe(400);
    expect(await aborted.text()).not.toContain("PRIVATE_QUERY_CANARY");
    expect(cancel).toHaveBeenCalledOnce();
    const broken = new ReadableStream<Uint8Array>({ start(c) { c.error(new Error(TOKEN)); } });
    const res = await contextPOST(streamRequest(broken));
    expect(res.status).toBe(400);
    expect(await res.text()).not.toContain(TOKEN);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

});

describe("sources and readiness", () => {
  it("proxies sources", async () => {
    upstream = { status: 200, body: sourcesResponse };
    expect((await sourcesGET(get("/api/cf/sources"))).status).toBe(200);
    expect(upstreamUrl().pathname).toBe("/v1/public/sources");
  });
  it("passes a 503 readiness document (not an error envelope) through", async () => {
    upstream = { status: 503, body: { ...readyResponse, status: "not_ready" } };
    const res = await readyGET(get("/api/cf/ready"));
    expect(res.status).toBe(503);
    expect((await res.json()).status).toBe("not_ready");
  });
});

describe("sandbox proxy", () => {
  beforeEach(() => { process.env.CONTEXTFORGE_WEB_SANDBOX = "true"; });

  it("is a 404 unless explicitly enabled, and never on a public profile", async () => {
    delete process.env.CONTEXTFORGE_WEB_SANDBOX;
    expect((await sbSearchGET(get("/api/cf/sandbox/search?q=x", { headers: { "x-cf-demo-token": TOKEN } }))).status).toBe(404);
    process.env.CONTEXTFORGE_WEB_SANDBOX = "true";
    process.env.CONTEXTFORGE_WEB_PROFILE = "public";
    expect((await sbSearchGET(get("/api/cf/sandbox/search?q=x", { headers: { "x-cf-demo-token": TOKEN } }))).status).toBe(404);
    expect((await sbContextPOST(post("/api/cf/sandbox/context", { query: "x" }, { "x-cf-demo-token": TOKEN }))).status).toBe(404);
    expect((await (await configGET(get("/api/cf/config"))).json()).sandboxEnabled).toBe(false);
    expect(fetchSpy).not.toHaveBeenCalled();
  });
  it("needs a well-formed token header; the token never travels in the URL or query", async () => {
    for (const t of ["", "cfs_short", `${TOKEN}x`, "Bearer abc", "x".repeat(47)]) {
      const res = await sbSearchGET(get("/api/cf/sandbox/search?q=x", { headers: t ? { "x-cf-demo-token": t } : {} }));
      expect(res.status).toBe(401);
      expect((await res.json()).error.code).toBe("unauthenticated");
    }
    expect(fetchSpy).not.toHaveBeenCalled();
    upstream = { status: 200, body: searchResponse({ scope: "sandbox" }) };
    const res = await sbSearchGET(get(`/api/cf/sandbox/search?q=x&token=${TOKEN}&mode=bm25&repo=fastapi/fastapi`, { headers: { "x-cf-demo-token": TOKEN } }));
    expect(res.status).toBe(200);
    const u = upstreamUrl();
    expect(u.pathname).toBe("/v1/sandbox/search");
    expect(u.toString()).not.toContain(TOKEN);
    expect(u.searchParams.has("repo")).toBe(false); // public-only filters are not forwarded
    expect((upstreamInit().headers as Record<string, string>).authorization).toBe(`Bearer ${TOKEN}`);
  });
  it("forwards the API's 401 and does not echo the token anywhere", async () => {
    upstream = { status: 401, body: errorBody("unauthenticated", "authentication required") };
    const res = await sbSearchGET(get("/api/cf/sandbox/search?q=x", { headers: { "x-cf-demo-token": TOKEN } }));
    expect(res.status).toBe(401);
    expect(await res.text()).not.toContain(TOKEN);
  });
  it("context route validates the body and rejects forged identity fields", async () => {
    const h = { "x-cf-demo-token": TOKEN };
    expect((await sbContextPOST(post("/api/cf/sandbox/context", { query: "x", tenant_id: "globex-sec" }, h))).status).toBe(400);
    upstream = { status: 200, body: contextResponse({ scope: "sandbox" }) };
    expect((await sbContextPOST(post("/api/cf/sandbox/context", { query: "x" }, h))).status).toBe(200);
    expect(upstreamUrl().pathname).toBe("/v1/sandbox/context");
    expect(JSON.stringify(JSON.parse(String(upstreamInit().body)))).not.toContain(TOKEN);
  });
});

describe("server configuration", () => {
  it("defaults to the loopback API and keeps the base server-side", () => {
    expect(serverConfig({} as NodeJS.ProcessEnv)).toMatchObject({ apiBase: "http://127.0.0.1:8000", sandboxEnabled: false });
  });
  it.each(["http://example.com:8000", "http://10.0.0.5:8000", "ftp://127.0.0.1", "http://user:pw@127.0.0.1:8000", "http://127.0.0.1:8000/path?x=1", "nonsense"])("refuses API base %s", (b) => {
    expect(() => serverConfig({ CONTEXTFORGE_API_BASE: b } as unknown as NodeJS.ProcessEnv)).toThrow(ConfigError);
  });
  it("allows a remote base only with an explicit flag, and clamps the timeout", () => {
    const c = serverConfig({ CONTEXTFORGE_API_BASE: "https://api.internal.example", CONTEXTFORGE_WEB_ALLOW_REMOTE_API: "true", CONTEXTFORGE_WEB_TIMEOUT_MS: "999999" } as unknown as NodeJS.ProcessEnv);
    expect(c.apiBase).toBe("https://api.internal.example");
    expect(c.timeoutMs).toBe(30000);
  });
  it("a misconfigured server answers generically and does not leak the setting", async () => {
    process.env.CONTEXTFORGE_API_BASE = "http://evil.example:9";
    const res = await searchGET(get("/api/cf/search?q=x"));
    expect(res.status).toBe(500);
    expect(await res.text()).not.toContain("evil.example");
    expect(fetchSpy).not.toHaveBeenCalled();
  });
  it("the config route exposes only the sandbox flag and profile", async () => {
    process.env.CONTEXTFORGE_WEB_SANDBOX = "true";
    expect(await (await configGET(get("/api/cf/config"))).json()).toEqual({ sandboxEnabled: true, profile: "local" });
  });
});
