import "server-only";
import { randomUUID } from "node:crypto";

import { LIMITS, MODES, REPO_PATTERN, SOURCE_TYPES, STATES, UNITS } from "../limits";
import { serverConfig, type ServerConfig } from "./config";

/**
 * Narrow same-origin proxy to the ContextForge API.
 *
 * - Only fixed upstream paths can be reached; the browser never supplies a URL, host or path.
 * - Inputs are validated and re-serialised; unknown parameters are dropped, never forwarded.
 * - Requests are bounded (body size, response size, timeout); responses are never cached.
 * - The upstream status and (validated) JSON body are preserved; raw exception text, upstream
 *   headers, query text and credentials are never returned or logged (this module never logs).
 * - Scope and identity stay server-resolved: the only credential is the optional operator-issued
 *   demo bearer token, taken from a request HEADER (never a URL) and forwarded as-is.
 */

export type UpstreamPath =
  | "/v1/public/search"
  | "/v1/public/context"
  | "/v1/public/sources"
  | "/v1/sandbox/search"
  | "/v1/sandbox/context"
  | "/readyz";

const MAX_BODY_BYTES = 4096;
const BODY_DEADLINE_MS = 5000;
const MAX_RESPONSE_BYTES = 2 * 1024 * 1024;
const PASS_STATUS = new Set([200, 401, 413, 422, 429, 500, 503, 504]);

const NO_STORE = {
  "Cache-Control": "no-store",
  "Content-Type": "application/json",
  "X-Content-Type-Options": "nosniff",
};

export function jsonError(status: number, code: string, message: string, requestId = "proxy"): Response {
  return new Response(JSON.stringify({ error: { code, message, request_id: requestId } }), {
    status,
    headers: NO_STORE,
  });
}

export function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: NO_STORE });
}

/** Only canonical loopback host literals and valid TCP ports on the fixed local HTTP profile. */
function localOrigin(host: string): string | null {
  const match = /^(localhost|127\.0\.0\.1|\[::1\])(?::(\d{1,5}))?$/i.exec(host);
  if (!match || (match[2] !== undefined && (Number(match[2]) < 1 || Number(match[2]) > 65535))) return null;
  return new URL(`http://${host}`).origin;
}

/** DNS-rebinding / cross-site guard. The local listener is HTTP; forwarded headers and the
 * framework's rewritten request URL are not authority for the browser's original scheme/host. */
export function originProblem(req: Request): Response | null {
  const expected = localOrigin(req.headers.get("host") ?? "");
  if (!expected) return jsonError(403, "forbidden_host", "this interface only answers on a loopback address");

  const origin = req.headers.get("origin");
  if (origin !== null) {
    // Origin is a serialized origin, not a URL with a path, userinfo, or multiple origins.
    const match = /^http:\/\/([^/?#]+)$/i.exec(origin);
    if (!match || localOrigin(match[1]!) !== expected) {
      return jsonError(403, "forbidden_origin", "cross-origin requests are not accepted");
    }
  }
  if (req.headers.get("sec-fetch-site") === "cross-site") {
    return jsonError(403, "forbidden_origin", "cross-origin requests are not accepted");
  }
  return null;
}

export type Parsed<T> = { ok: true; value: T } | { ok: false; response: Response };
const bad = (message: string): { ok: false; response: Response } => ({
  ok: false,
  response: jsonError(400, "rejected_input", message),
});

function intIn(raw: string | null, min: number, max: number, dflt: number): number | null {
  if (raw === null || raw === "") return dflt;
  if (!/^\d{1,4}$/.test(raw)) return null;
  const n = Number(raw);
  return n >= min && n <= max ? n : null;
}

/** Validate search query parameters and return the sanitised query string to forward. */
export function parseSearchParams(sp: URLSearchParams, sandbox: boolean): Parsed<URLSearchParams> {
  const q = (sp.get("q") ?? "").trim();
  if (!q || q.length > LIMITS.maxQueryChars) return bad(`q must be 1-${LIMITS.maxQueryChars} characters`);
  const out = new URLSearchParams({ q });
  const mode = sp.get("mode") ?? "bm25";
  if (!(MODES as readonly string[]).includes(mode)) return bad("mode is not allowed");
  out.set("mode", mode);
  const unit = sp.get("unit") ?? "section";
  if (!(UNITS as readonly string[]).includes(unit)) return bad("unit is not allowed");
  out.set("unit", unit);
  const limit = intIn(sp.get("limit"), 1, LIMITS.maxLimit, LIMITS.pageSize);
  const offset = intIn(sp.get("offset"), 0, LIMITS.maxWindow, 0);
  if (limit === null || offset === null || limit + offset > LIMITS.maxWindow) return bad("limit/offset out of range");
  out.set("limit", String(limit));
  out.set("offset", String(offset));
  const degraded = sp.get("allow_degraded");
  if (degraded !== null && degraded !== "true" && degraded !== "false") return bad("allow_degraded must be true or false");
  if (degraded) out.set("allow_degraded", degraded);
  if (!sandbox) {
    // Filters exist on the public route only (the sandbox API has none).
    const repo = sp.get("repo");
    if (repo) {
      if (!REPO_PATTERN.test(repo)) return bad("repo is not allowed");
      out.set("repo", repo);
    }
    const state = sp.get("state");
    if (state) {
      if (!(STATES as readonly string[]).includes(state)) return bad("state is not allowed");
      out.set("state", state);
    }
    const st = sp.get("source_type");
    if (st) {
      if (!(SOURCE_TYPES as readonly string[]).includes(st)) return bad("source_type is not allowed");
      out.set("source_type", st);
    }
  }
  return { ok: true, value: out };
}

export type ContextBody = {
  query: string;
  mode: string;
  max_items: number;
  token_budget: number;
  allow_degraded: boolean;
};

const CONTEXT_FIELDS = new Set(["query", "mode", "max_items", "token_budget", "allow_degraded"]);

export async function parseContextBody(req: Request): Promise<Parsed<ContextBody>> {
  if ((req.headers.get("content-type") ?? "").split(";")[0]?.trim().toLowerCase() !== "application/json") {
    return bad("content-type must be application/json");
  }
  const deadline = new AbortController();
  const timer = setTimeout(() => deadline.abort(new DOMException("body deadline", "TimeoutError")), BODY_DEADLINE_MS);
  let input: CappedRead;
  try {
    input = await readCapped(req, MAX_BODY_BYTES, AbortSignal.any([deadline.signal, req.signal]), performance.now() + BODY_DEADLINE_MS);
  } finally {
    clearTimeout(timer);
  }
  if (!input.ok) {
    if (input.kind === "oversize") return { ok: false, response: jsonError(413, "payload_too_large", "request body too large") };
    if (input.kind === "timeout") return { ok: false, response: jsonError(408, "request_timeout", "request body did not arrive in time") };
    return bad("request body could not be read");
  }
  const text = input.text;
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    return bad("body is not valid JSON");
  }
  if (typeof body !== "object" || body === null || Array.isArray(body)) return bad("body must be an object");
  const rec = body as Record<string, unknown>;
  if (Object.keys(rec).some((k) => !CONTEXT_FIELDS.has(k))) return bad("body contains a field that is not accepted");
  const query = typeof rec.query === "string" ? rec.query.trim() : "";
  if (!query || query.length > LIMITS.maxQueryChars) return bad(`query must be 1-${LIMITS.maxQueryChars} characters`);
  const mode = rec.mode ?? "hybrid";
  if (typeof mode !== "string" || !(MODES as readonly string[]).includes(mode)) return bad("mode is not allowed");
  const items = rec.max_items ?? LIMITS.itemsDefault;
  const budget = rec.token_budget ?? LIMITS.budgetDefault;
  const deg = rec.allow_degraded ?? false;
  if (!Number.isInteger(items) || (items as number) < LIMITS.itemsMin || (items as number) > LIMITS.itemsMax) return bad("max_items out of range");
  if (!Number.isInteger(budget) || (budget as number) < LIMITS.budgetMin || (budget as number) > LIMITS.budgetMax) return bad("token_budget out of range");
  if (typeof deg !== "boolean") return bad("allow_degraded must be a boolean");
  return {
    ok: true,
    value: { query, mode, max_items: items as number, token_budget: budget as number, allow_degraded: deg },
  };
}

export function tokenFrom(req: Request): { ok: true; token: string } | { ok: false; response: Response } {
  const t = req.headers.get("x-cf-demo-token") ?? "";
  if (!LIMITS.tokenPattern.test(t)) {
    // Same generic body as the API's own 401: no hint whether a token was absent or malformed.
    return { ok: false, response: jsonError(401, "unauthenticated", "authentication required") };
  }
  return { ok: true, token: t };
}

type CappedRead = { ok: true; text: string } | { ok: false; kind: "oversize" | "timeout" | "read_error" };
type BodyStream = Pick<Request, "headers" | "body">;

function isTimeout(error: unknown): boolean {
  return typeof error === "object" && error !== null && "name" in error && error.name === "TimeoutError";
}

/** Abort the pending read independently of stream cooperation. Cancel without waiting for an
 * untrusted/slow underlying source's cancel promise. Decode once, strictly, after the byte cap. */
async function readCapped(input: BodyStream, maxBytes: number, signal: AbortSignal, deadlineAt: number): Promise<CappedRead> {
  const declared = input.headers.get("content-length");
  if (declared !== null && (!/^\d+$/.test(declared) || Number(declared) > maxBytes)) {
    void input.body?.cancel().catch(() => undefined);
    return { ok: false, kind: /^\d+$/.test(declared) ? "oversize" : "read_error" };
  }
  if (!input.body) return { ok: true, text: "" };
  let reader: ReadableStreamDefaultReader<Uint8Array>;
  try {
    reader = input.body.getReader();
  } catch {
    return { ok: false, kind: "read_error" };
  }
  let buf = new Uint8Array(Math.min(maxBytes, 4096));
  let total = 0;
  let completed = false;
  try {
    for (;;) {
      if (signal.aborted) throw signal.reason;
      if (performance.now() >= deadlineAt) return { ok: false, kind: "timeout" };
      // Register only one abort listener per read; remove it as soon as that read settles.
      // Reusing a single pending Promise.race loser can retain handlers for every tiny chunk.
      let stop!: () => void;
      const stopped = new Promise<never>((_, reject) => {
        stop = () => reject(signal.reason);
        signal.addEventListener("abort", stop, { once: true });
        if (signal.aborted) stop();
      });
      let step: ReadableStreamReadResult<Uint8Array>;
      try {
        step = await Promise.race([stopped, reader.read()]);
      } finally {
        signal.removeEventListener("abort", stop);
      }
      if (step.done) {
        completed = true;
        break;
      }
      const value = step.value;
      if (total + value.byteLength > maxBytes) return { ok: false, kind: "oversize" };
      if (total + value.byteLength > buf.byteLength) {
        const grown = new Uint8Array(Math.min(maxBytes, Math.max(buf.byteLength * 2, total + value.byteLength)));
        grown.set(buf.subarray(0, total));
        buf = grown;
      }
      buf.set(value, total);
      total += value.byteLength;
    }
    if (signal.aborted) throw signal.reason;
    if (performance.now() >= deadlineAt) return { ok: false, kind: "timeout" };
    return { ok: true, text: new TextDecoder("utf-8", { fatal: true }).decode(buf.subarray(0, total)) };
  } catch (error) {
    return { ok: false, kind: isTimeout(error) || (signal.aborted && isTimeout(signal.reason)) ? "timeout" : "read_error" };
  } finally {
    if (!completed) void reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

/** Exact status + code contract from the API. No upstream free text is reflected in errors. */
const SAFE_ERRORS: Readonly<Record<string, readonly [number, string]>> = {
  unauthenticated: [401, "authentication required"],
  payload_too_large: [413, "request body too large"],
  invalid_request: [422, "invalid request parameters"],
  too_many_requests: [429, "too many concurrent searches"],
  internal_error: [500, "internal error"],
  search_unavailable: [503, "search is temporarily unavailable"],
  unavailable: [503, "service is temporarily unavailable"],
  semantic_unavailable: [503, "semantic search is unavailable; retry with keyword mode or opt in to labelled fallback"],
  search_timeout: [504, "search timed out"],
};

function safeUpstreamError(status: number, parsed: unknown): Response {
  const envelope = typeof parsed === "object" && parsed !== null
    ? (parsed as { error?: unknown }).error : undefined;
  const e = typeof envelope === "object" && envelope !== null
    ? envelope as { code?: unknown; message?: unknown; request_id?: unknown } : undefined;
  if (e && typeof e.code === "string" && typeof e.message === "string" && typeof e.request_id === "string" &&
      Object.hasOwn(SAFE_ERRORS, e.code)) {
    const entry = SAFE_ERRORS[e.code];
    if (entry && entry[0] === status) {
      // FastAPI issues UUID4 hex request IDs. Anything else is replaced, never truncated/reflected.
      const id = /^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$/.test(e.request_id)
        ? e.request_id : randomUUID().replace(/-/g, "");
      return jsonError(status, e.code, entry[1], id);
    }
  }
  return jsonError(502, "bad_gateway", "the API returned an unexpected error body");
}

type ForwardOptions = {
  path: UpstreamPath;
  method: "GET" | "POST";
  query?: URLSearchParams;
  body?: unknown;
  token?: string;
  /** `/readyz` answers 503 with a readiness document rather than an error envelope. */
  readiness?: boolean;
  config?: ServerConfig;
};

export async function forward(opts: ForwardOptions): Promise<Response> {
  let cfg: ServerConfig;
  try {
    cfg = opts.config ?? serverConfig();
  } catch {
    return jsonError(500, "config_error", "the web server is misconfigured");
  }
  const qs = opts.query && [...opts.query.keys()].length ? `?${opts.query.toString()}` : "";
  const headers: Record<string, string> = { accept: "application/json" };
  if (opts.token) headers.authorization = `Bearer ${opts.token}`;
  if (opts.body !== undefined) headers["content-type"] = "application/json";
  const deadlineAt = performance.now() + cfg.timeoutMs;
  const deadline = AbortSignal.timeout(cfg.timeoutMs);
  let upstream: Response;
  try {
    upstream = await fetch(`${cfg.apiBase}${opts.path}${qs}`, {
      method: opts.method,
      headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
      cache: "no-store",
      redirect: "error",
      signal: deadline,
    });
  } catch (e) {
    const timedOut = deadline.aborted || isTimeout(e);
    return timedOut
      ? jsonError(504, "proxy_timeout", "the API did not answer in time")
      : jsonError(502, "backend_unreachable", "the ContextForge API is not reachable");
  }
  const body = await readCapped(upstream, MAX_RESPONSE_BYTES, deadline, deadlineAt);
  if (!body.ok) {
    if (body.kind === "timeout") return jsonError(504, "proxy_timeout", "the API did not answer in time");
    return jsonError(502, "bad_gateway", body.kind === "oversize" ? "the API response was too large" : "the API response could not be read");
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(body.text);
  } catch {
    return jsonError(502, "bad_gateway", "the API returned something that is not JSON");
  }
  if (!PASS_STATUS.has(upstream.status)) {
    return jsonError(502, "bad_gateway", "the API returned an unexpected status");
  }
  if (upstream.status !== 200 && !(opts.readiness && upstream.status === 503)) {
    return safeUpstreamError(upstream.status, parsed);
  }
  return json(upstream.status, parsed);
}
