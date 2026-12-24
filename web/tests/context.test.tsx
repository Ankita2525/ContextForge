import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ContextExplorer } from "@/components/ContextExplorer";
import { curlExample } from "@/components/ContextPanel";
import { contextResponse, errorBody, mockFetch, type Route } from "./fixtures/data";

afterEach(() => vi.unstubAllGlobals());

function setup(route: Route) {
  const m = mockFetch((url, init) => (url.pathname === "/api/cf/context" ? route(url, init) : { status: 404, body: errorBody("nf") }));
  vi.stubGlobal("fetch", m.fn);
  const user = userEvent.setup();
  render(<ContextExplorer />);
  return { user, m };
}
const query = () => screen.getByLabelText("Query");

describe("Context API explorer", () => {
  it("sends the real request body and shows budget accounting from the response", async () => {
    const { user, m } = setup(() => ({ status: 200, body: contextResponse() }));
    await user.type(query(), "request validation");
    await user.click(screen.getByRole("radio", { name: "Keyword" }));
    await user.clear(screen.getByLabelText(/Max items/));
    await user.type(screen.getByLabelText(/Max items/), "3");
    await user.clear(screen.getByLabelText(/Budget, estimated tokens/));
    await user.type(screen.getByLabelText(/Budget, estimated tokens/), "900");
    await user.click(screen.getByRole("button", { name: /fetch evidence/i }));
    await screen.findAllByTestId("evidence");
    expect(JSON.parse(String(m.calls[0]!.init!.body))).toEqual({ query: "request validation", mode: "bm25", max_items: 3, token_budget: 900, allow_degraded: false });
    const meter = screen.getByRole("img", { name: /612 of 2000 estimated tokens used/ });
    expect(meter).toBeInTheDocument();
    expect(screen.getByText(/Truncated/).parentElement?.textContent).toContain("1");
    expect(screen.getByText(/Omitted for budget\/size/).parentElement?.textContent).toContain("2");
    expect(screen.getByText(/Remaining/).parentElement?.textContent).toContain("1388");
    expect(screen.getByText(/It does not mean anything was hidden for permission reasons/)).toBeInTheDocument();
  });
  it("labels the budget as estimated tokens of the evidence JSON, not a model tokenizer or a cost", () => {
    setup(() => ({ status: 200, body: contextResponse() }));
    const hint = screen.getByText(/estimated tokens of the evidence JSON/);
    expect(hint.parentElement?.textContent).toMatch(/not a model tokenizer and not a cost/);
    expect(hint.parentElement?.textContent).toMatch(/default is 2000/);
    expect(hint.parentElement?.textContent).toMatch(/64 KiB/);
  });
  it("renders evidence text as plain text: no markup, no highlights, no script", async () => {
    const { user } = setup(() => ({ status: 200, body: contextResponse() }));
    await user.type(query(), "x");
    await user.click(screen.getByRole("button", { name: /fetch evidence/i }));
    const card = await screen.findByTestId("evidence");
    expect(card.textContent).toContain("plain <b>text</b> & <mark>not highlighted</mark>");
    expect(card.querySelector("b")).toBeNull();
    expect(card.querySelector("mark")).toBeNull();
    expect(within(card).getByRole("link", { name: /cited source/i })).toHaveAttribute("href", expect.stringMatching(/^https:\/\/github\.com\//));
  });
  it("a small budget can legitimately return nothing and says so", async () => {
    const { user } = setup(() => ({ status: 200, body: contextResponse({ evidence: [], incomplete: true, budget: { ...contextResponse().budget, limit: 64, used: 0, remaining: 64, items_truncated: 0, items_omitted_for_budget: 1 } }) }));
    await user.type(query(), "x");
    await user.clear(screen.getByLabelText(/Budget, estimated tokens/));
    await user.type(screen.getByLabelText(/Budget, estimated tokens/), "64");
    await user.click(screen.getByRole("button", { name: /fetch evidence/i }));
    expect(await screen.findByText("No evidence returned")).toBeInTheDocument();
    expect(screen.getByText(/items cost roughly 400–600 estimated tokens each/)).toBeInTheDocument();
  });
  it("blocks out-of-range budgets and items before any request", async () => {
    const { user, m } = setup(() => ({ status: 200, body: contextResponse() }));
    await user.type(query(), "x");
    await user.clear(screen.getByLabelText(/Budget, estimated tokens/));
    await user.type(screen.getByLabelText(/Budget, estimated tokens/), "10");
    expect(screen.getByRole("button", { name: /fetch evidence/i })).toBeDisabled();
    expect(m.calls).toHaveLength(0);
  });
  it("shows the JSON verbatim as escaped text and copies it", async () => {
    const { user } = setup(() => ({ status: 200, body: contextResponse() }));
    const write = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText: write }, configurable: true });
    await user.type(query(), "x");
    await user.click(screen.getByRole("button", { name: /fetch evidence/i }));
    const pre = await screen.findByLabelText(/response JSON \(JSON\)/);
    expect(pre.textContent).toContain('"schema_version": "context/1"');
    expect(pre.textContent).toContain("plain <b>text</b>");
    expect(pre.querySelector("b")).toBeNull();
    await user.click(screen.getByRole("button", { name: /copy response json/i }));
    expect(write).toHaveBeenCalledOnce();
    expect(JSON.parse(String((write.mock.calls[0] as unknown[])[0])).scope).toBe("public");
    expect(await screen.findByText("Copied.")).toBeInTheDocument();
  });
  it("offers a curl example with placeholders only (no credentials, no API address)", async () => {
    const { user } = setup(() => ({ status: 200, body: contextResponse() }));
    await user.type(query(), "it's \"quoted\"");
    await user.click(screen.getByRole("button", { name: /fetch evidence/i }));
    const pre = await screen.findByText(/curl -s -X POST/);
    expect(pre.textContent).toContain("$CONTEXTFORGE_API/v1/public/context");
    expect(pre.textContent).not.toMatch(/Authorization|cfs_|127\.0\.0\.1/);
    expect(curlExample("sandbox", { query: "a'b", mode: "bm25", max_items: 1, token_budget: 64, allow_degraded: false })).toContain('Authorization: Bearer $CF_DEMO_TOKEN');
    expect(curlExample("public", { query: "a'b", mode: "bm25", max_items: 1, token_budget: 64, allow_degraded: false })).toContain("a'\\''b");
  });
  it("shows errors and the labelled fallback", async () => {
    const { user } = setup(() => ({ status: 503, body: errorBody("search_unavailable") }));
    await user.type(query(), "x");
    await user.click(screen.getByRole("button", { name: /fetch evidence/i }));
    expect(await screen.findByText(/Verification is unavailable/)).toBeInTheDocument();
  });
  it("labels degraded evidence", async () => {
    const { user } = setup(() => ({ status: 200, body: contextResponse({ mode_served: "bm25", degraded: { requested: "hybrid", served: "bm25", reason: "embedder_unavailable" } }) }));
    await user.type(query(), "x");
    await user.click(screen.getByRole("button", { name: /fetch evidence/i }));
    expect(await screen.findByText("Labelled keyword fallback")).toBeInTheDocument();
  });
});
