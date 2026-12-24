import { z } from "zod";
import type { Mode, Unit } from "./limits";
import {
  ConfigSchema,
  ContextResponseSchema,
  ErrorEnvelopeSchema,
  ReadySchema,
  SearchResponseSchema,
  SourcesResponseSchema,
  type ContextResponse,
  type Ready,
  type SearchResponse,
  type SourcesResponse,
  type WebConfig,
} from "./schemas";

export type FailureKind =
  | "auth"
  | "authority_unavailable"
  | "semantic_unavailable"
  | "rate_limited"
  | "timeout"
  | "invalid"
  | "disabled"
  | "unreachable"
  | "server"
  | "network"
  | "bad_response"
  | "aborted";

export type Failure = {
  kind: FailureKind;
  status: number;
  code: string;
  /** Only ever the API's own short, non-sensitive message (or empty). */
  detail: string;
  requestId: string | null;
};

export type Result<T> = { ok: true; data: T } | { ok: false; failure: Failure };

function classify(status: number, code: string): FailureKind {
  if (status === 401) return "auth";
  if (status === 404 && code === "sandbox_disabled") return "disabled";
  if (status === 429) return "rate_limited";
  if (status === 408 || status === 504) return "timeout";
  if (status === 503 && code === "semantic_unavailable") return "semantic_unavailable";
  if (status === 503) return "authority_unavailable";
  if (status === 502) return "unreachable";
  if (status === 400 || status === 413 || status === 422) return "invalid";
  return "server";
}

async function call<T>(url: string, init: RequestInit, schema: z.ZodType<T>, signal?: AbortSignal): Promise<Result<T>> {
  let res: Response;
  try {
    res = await fetch(url, { ...init, signal, cache: "no-store", credentials: "same-origin", redirect: "error" });
  } catch (e) {
    const aborted = e instanceof DOMException && e.name === "AbortError";
    return { ok: false, failure: { kind: aborted ? "aborted" : "network", status: 0, code: aborted ? "aborted" : "network", detail: "", requestId: null } };
  }
  let body: unknown;
  try {
    body = await res.json();
  } catch {
    return { ok: false, failure: { kind: "bad_response", status: res.status, code: "bad_response", detail: "", requestId: null } };
  }
  const readiness = url.startsWith("/api/cf/ready");
  if (res.status === 200 || (readiness && res.status === 503)) {
    const parsed = schema.safeParse(body);
    if (parsed.success) return { ok: true, data: parsed.data };
    return { ok: false, failure: { kind: "bad_response", status: res.status, code: "bad_response", detail: "", requestId: null } };
  }
  const env = ErrorEnvelopeSchema.safeParse(body);
  if (!env.success) {
    return { ok: false, failure: { kind: "bad_response", status: res.status, code: "bad_response", detail: "", requestId: null } };
  }
  const { code, message, request_id } = env.data.error;
  return {
    ok: false,
    failure: { kind: classify(res.status, code), status: res.status, code, detail: message, requestId: request_id },
  };
}

export type SearchParams = {
  q: string;
  mode: Mode;
  unit: Unit;
  limit: number;
  offset: number;
  repo?: string;
  state?: string;
  sourceType?: string;
  allowDegraded: boolean;
};

function searchQuery(p: SearchParams, sandbox: boolean): string {
  const sp = new URLSearchParams({ q: p.q, mode: p.mode, unit: p.unit, limit: String(p.limit), offset: String(p.offset) });
  if (p.allowDegraded) sp.set("allow_degraded", "true");
  if (!sandbox) {
    if (p.repo) sp.set("repo", p.repo);
    if (p.state) sp.set("state", p.state);
    if (p.sourceType) sp.set("source_type", p.sourceType);
  }
  return sp.toString();
}

export const searchPublic = (p: SearchParams, signal?: AbortSignal): Promise<Result<SearchResponse>> =>
  call(`/api/cf/search?${searchQuery(p, false)}`, {}, SearchResponseSchema, signal);

/** The demo token travels in a request HEADER to the same-origin proxy: never in a URL or body. */
export const searchSandbox = (token: string, p: SearchParams, signal?: AbortSignal): Promise<Result<SearchResponse>> =>
  call(`/api/cf/sandbox/search?${searchQuery(p, true)}`, { headers: { "x-cf-demo-token": token } }, SearchResponseSchema, signal);

export type ContextParams = { query: string; mode: Mode; max_items: number; token_budget: number; allow_degraded: boolean };

export const contextPublic = (b: ContextParams, signal?: AbortSignal): Promise<Result<ContextResponse>> =>
  call("/api/cf/context", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(b) }, ContextResponseSchema, signal);

export const contextSandbox = (token: string, b: ContextParams, signal?: AbortSignal): Promise<Result<ContextResponse>> =>
  call(
    "/api/cf/sandbox/context",
    { method: "POST", headers: { "content-type": "application/json", "x-cf-demo-token": token }, body: JSON.stringify(b) },
    ContextResponseSchema,
    signal,
  );

export const getSources = (signal?: AbortSignal): Promise<Result<SourcesResponse>> => call("/api/cf/sources", {}, SourcesResponseSchema, signal);
export const getReady = (signal?: AbortSignal): Promise<Result<Ready>> => call("/api/cf/ready", {}, ReadySchema, signal);
export const getConfig = (signal?: AbortSignal): Promise<Result<WebConfig>> => call("/api/cf/config", {}, ConfigSchema, signal);
