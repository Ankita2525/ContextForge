import { render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SourcesView } from "@/components/SourcesView";
import { errorBody, mockFetch, readyResponse, sourcesResponse } from "./fixtures/data";

afterEach(() => vi.unstubAllGlobals());

describe("source status", () => {
  it("renders only fields the API provided and explains freshness", async () => {
    vi.stubGlobal("fetch", mockFetch((u) => (u.pathname === "/api/cf/sources" ? { status: 200, body: sourcesResponse } : { status: 200, body: readyResponse })).fn);
    render(<SourcesView />);
    const cards = await screen.findAllByTestId("source");
    expect(cards).toHaveLength(2);
    const issues = cards[0]!;
    expect(within(issues).getByText(/incremental sync · local-only excerpts/)).toBeInTheDocument();
    expect(within(issues).getByText(/2026-12-22 21:11:45 UTC/)).toBeInTheDocument();
    expect(within(issues).getByText(/older history not backfilled/)).toBeInTheDocument();
    const docs = cards[1]!;
    expect(within(docs).getByText("7cc661ea2f63…")).toBeInTheDocument();
    expect(within(docs).getByText(/ingested = pinned/)).toBeInTheDocument();
    expect(within(docs).getByText(/116 pages · 763 sections/)).toBeInTheDocument();
    expect(within(docs).getByText(/pinned snapshot, not live/)).toBeInTheDocument();
    expect(screen.getByText(/not as the upstream project today/)).toBeInTheDocument();
    expect(screen.getByText(/1306 of 1306 active documents have a vector/)).toBeInTheDocument();
    expect(screen.getByText(/Vector coverage counts only the public corpus/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/sandbox|acme|tenant/i);
  });
  it("withholds non-allowlisted repository licence links while retaining provenance text", async () => {
    const s = structuredClone(sourcesResponse);
    s.sources[0]!.repository_license_url = "https://evil.example/phish";
    vi.stubGlobal("fetch", mockFetch((u) => (u.pathname === "/api/cf/sources" ? { status: 200, body: s } : { status: 200, body: readyResponse })).fn);
    render(<SourcesView />);
    const card = (await screen.findAllByTestId("source"))[0]!;
    expect(within(card).getByText(/link withheld/)).toBeInTheDocument();
    expect(card.querySelector('a[href*="evil.example"]')).toBeNull();
  });
  it("reports unknown timestamps and an error rather than inventing them, and a not-ready service", async () => {
    const s = structuredClone(sourcesResponse);
    s.sources[0]!.last_success_at = null;
    s.sources[0]!.last_attempt_at = null;
    s.sources[0]!.last_status = "failed";
    s.sources[0]!.last_error = "rate limited";
    vi.stubGlobal("fetch", mockFetch((u) => (u.pathname === "/api/cf/sources" ? { status: 200, body: s } : { status: 503, body: { ...readyResponse, status: "not_ready", checks: { search: { ok: false, detail: "cluster red" }, database: { ok: true, detail: "ok" } } } })).fn);
    render(<SourcesView />);
    const card = (await screen.findAllByTestId("source"))[0]!;
    expect(within(card).getAllByText("unknown").length).toBeGreaterThanOrEqual(2);
    expect(within(card).getByText("rate limited")).toBeInTheDocument();
    expect(within(card).getByText("failed")).toBeInTheDocument();
    expect(await screen.findByText("not ready")).toBeInTheDocument();
    expect(screen.getByText(/failing · cluster red/)).toBeInTheDocument();
  });
  it("shows a failure banner when the API is down", async () => {
    vi.stubGlobal("fetch", mockFetch(() => ({ status: 502, body: errorBody("backend_unreachable") })).fn);
    render(<SourcesView />);
    expect((await screen.findAllByText(/not reachable/)).length).toBeGreaterThan(0);
  });
});
