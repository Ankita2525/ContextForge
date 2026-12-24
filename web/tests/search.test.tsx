import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SearchWorkspace } from "@/components/SearchWorkspace";
import { errorBody, mockFetch, readyResponse, result, searchResponse, sourcesResponse, type Route } from "./fixtures/data";

afterEach(() => vi.unstubAllGlobals());

function setup(searchRoute: Route) {
  const m = mockFetch((url, init) => {
    if (url.pathname === "/api/cf/sources") return { status: 200, body: sourcesResponse };
    if (url.pathname === "/api/cf/ready") return { status: 200, body: readyResponse };
    if (url.pathname === "/api/cf/search") return searchRoute(url, init);
    return { status: 404, body: errorBody("not_found") };
  });
  vi.stubGlobal("fetch", m.fn);
  const user = userEvent.setup();
  render(<SearchWorkspace />);
  const searches = () => m.calls.filter((c) => c.url.pathname === "/api/cf/search");
  return { user, m, searches };
}
const box = () => screen.getByRole("searchbox", { name: /search query/i });
async function type(user: ReturnType<typeof userEvent.setup>, text: string) {
  await user.clear(box());
  await user.type(box(), `${text}{Enter}`);
}

describe("landing", () => {
  it("states the real corpus from the sources endpoint and offers example chips that run real queries", async () => {
    const { user, searches } = setup(() => ({ status: 200, body: searchResponse() }));
    expect(await screen.findByText(/763/)).toBeInTheDocument();
    expect(screen.getByText(/Snapshots, not a live view of upstream/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "dependency injection" }));
    await screen.findAllByTestId("result");
    expect(searches()).toHaveLength(1);
    expect(searches()[0]!.url.searchParams.get("q")).toBe("dependency injection");
    expect(box()).toHaveValue("dependency injection");
  });
  it("shows a truthful message when source status cannot be loaded", async () => {
    const m = mockFetch(() => ({ status: 502, body: errorBody("backend_unreachable") }));
    vi.stubGlobal("fetch", m.fn);
    render(<SearchWorkspace />);
    expect(await screen.findByText(/Source status is unavailable/)).toBeInTheDocument();
  });
  it("the submit button is disabled for an empty query and Enter submits", async () => {
    const { user, searches } = setup(() => ({ status: 200, body: searchResponse() }));
    expect(screen.getByRole("button", { name: /^search$/i })).toBeDisabled();
    await type(user, "validation");
    await screen.findAllByTestId("result");
    expect(searches()).toHaveLength(1);
  });
  it("keyboard shortcut focuses and selects the query without submitting", async () => {
    const { user, searches } = setup(() => ({ status: 200, body: searchResponse() }));
    await user.type(box(), "example");
    await user.click(screen.getByRole("radio", { name: "Keyword" }));
    await user.keyboard("{Control>}k{/Control}");
    expect(box()).toHaveFocus();
    expect(searches()).toHaveLength(0);
  });

});

describe("modes, granularity and filters", () => {
  it("defines each mode and sends mode, unit and filters exactly as chosen", async () => {
    const { user, searches } = setup(() => ({ status: 200, body: searchResponse() }));
    await screen.findByText(/763/);
    expect(screen.getByText(/Keyword and semantic rankings merged with reciprocal rank fusion/)).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Keyword" }));
    expect(screen.getByText(/Lexical BM25/)).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Semantic" }));
    expect(screen.getByText(/matches meaning, not wording/)).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Documents" }));
    await user.selectOptions(screen.getByLabelText("Repository"), "example/docs");
    await user.selectOptions(screen.getByLabelText("Source type"), "github_issue");
    await user.selectOptions(screen.getByLabelText("Issue state"), "open");
    await user.click(screen.getByRole("checkbox", { name: /fall back to keyword/i }));
    await type(user, "streaming");
    await screen.findAllByTestId("result");
    const p = searches()[0]!.url.searchParams;
    expect(Object.fromEntries(p)).toEqual({ q: "streaming", mode: "vector", unit: "document", limit: "10", offset: "0", repo: "example/docs", source_type: "github_issue", state: "open", allow_degraded: "true" });
  });
  it("lists only repositories that the sources endpoint reports and disables the issue filter for documentation", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse() }));
    await screen.findByText(/763/);
    const repo = screen.getByLabelText("Repository");
    expect(within(repo).getAllByRole("option").map((o) => o.textContent)).toEqual(["Any repository", "example/app", "example/docs"]);
    await user.selectOptions(screen.getByLabelText("Source type"), "doc_section");
    expect(screen.getByLabelText("Issue state")).toBeDisabled();
  });
});

describe("results", () => {
  it("renders API data only: highlight via text nodes, safe links, no total count", async () => {
    const hostile = result(1, { title: "<img src=x onerror=alert(1)> Title", snippet_html: "&lt;script&gt;alert(1)&lt;/script&gt; <mark>hit</mark>", source_url: "javascript:alert(1)" });
    const issue = result(2, { source_type: "github_issue", source_id: "github_issue:example/app#1", repo: "example/app", state: "open", source_url: "https://github.com/example/app/issues/1" });
    const evil = result(3, { source_url: "https://evil.example/phish" });
    const { user } = setup(() => ({ status: 200, body: searchResponse({ results: [hostile, issue, evil], count: 3 }) }));
    await type(user, "x");
    const cards = await screen.findAllByTestId("result");
    expect(cards).toHaveLength(3);
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("script:not([src])")).toBeNull();
    expect(cards[0]!.textContent).toContain("<script>alert(1)</script>");
    expect(cards[0]!.querySelector("mark")?.textContent).toBe("hit");
    expect(within(cards[0]!).queryByRole("link")).toBeNull();
    expect(within(cards[0]!).getByText(/Source link withheld/)).toBeInTheDocument();
    expect(within(cards[1]!).getByText(/Issue · local-only/)).toBeInTheDocument();
    const link = within(cards[1]!).getByRole("link", { name: /open source/i });
    expect(link).toHaveAttribute("href", "https://github.com/example/app/issues/1");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
    expect(link).toHaveAttribute("target", "_blank");
    expect(within(cards[2]!).queryByRole("link")).toBeNull();
    expect(screen.getByText(/there is no global match count/i)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\b\d+ (results|matches) (found|total)/i);
  });
  it("explains the bounded candidate window even when results_bounded is false", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse({ results_bounded: false }) }));
    await type(user, "x");
    await screen.findAllByTestId("result");
    expect(screen.getByText(/Even when it is not full/)).toBeInTheDocument();
    expect(screen.queryByText("window full")).toBeNull();
  });
  it("flags a full window", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse({ results_bounded: true }) }));
    await type(user, "x");
    expect(await screen.findByText("window full")).toBeInTheDocument();
  });
  it("an empty result does not claim the topic is absent", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse({ results: [], count: 0 }) }));
    await type(user, "zzzz");
    expect(await screen.findByText(/No verified results in the candidate window/)).toBeInTheDocument();
    expect(screen.getByText(/does not prove the topic is absent/)).toBeInTheDocument();
  });
  it("labels degraded keyword results", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse({ retrieval: "bm25_lexical", mode_requested: "hybrid", degraded: { requested: "hybrid", served: "bm25", reason: "embedder_unavailable" }, rrf_k: null }) }));
    await type(user, "x");
    expect(await screen.findByText("Labelled keyword results")).toBeInTheDocument();
    expect(screen.getByText(/these are keyword results; they are not semantic results/)).toBeInTheDocument();
  });
});

describe("pagination", () => {
  it("uses has_more, offsets by the page size and never exceeds the API window", async () => {
    const { user, searches } = setup((url) => {
      const off = Number(url.searchParams.get("offset"));
      return { status: 200, body: searchResponse({ offset: off, has_more: true, results: [result(off + 1)], count: 1 }) };
    });
    await type(user, "x");
    await screen.findAllByTestId("result");
    expect(screen.getByRole("button", { name: /previous/i })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: /next/i }));
    await waitFor(() => expect(searches()).toHaveLength(2));
    expect(searches()[1]!.url.searchParams.get("offset")).toBe("10");
    await screen.findByText(/Page 2/);
    await user.click(screen.getByRole("button", { name: /previous/i }));
    await waitFor(() => expect(searches()).toHaveLength(3));
    expect(searches()[2]!.url.searchParams.get("offset")).toBe("0");
  });
  it("disables Next without has_more and at the end of the window", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse({ offset: 90, has_more: true, count: 1, results: [result(91)] }) }));
    await type(user, "x");
    await screen.findAllByTestId("result");
    expect(screen.getByRole("button", { name: /next/i })).toBeDisabled();
    expect(screen.getByText(/result window ends here/)).toBeInTheDocument();
  });
});

describe("failure states", () => {
  const cases: [number, string, RegExp][] = [
    [503, "search_unavailable", /Verification is unavailable/],
    [503, "semantic_unavailable", /Semantic search is unavailable/],
    [429, "too_many_requests", /Too many searches at once/],
    [504, "search_timeout", /The search timed out/],
    [422, "invalid_request", /That request was not accepted/],
    [502, "backend_unreachable", /not reachable/],
    [500, "internal_error", /Something went wrong/],
  ];
  it.each(cases)("shows a distinct, honest message for %i %s", async (status, code, title) => {
    const { user } = setup(() => ({ status, body: errorBody(code, "safe detail", "rid-1") }));
    await type(user, "x");
    expect(await screen.findByText(title)).toBeInTheDocument();
    expect(screen.queryAllByTestId("result")).toHaveLength(0);
  });
  it("authority failure says nothing unverified was shown and no fallback was used", async () => {
    const { user } = setup(() => ({ status: 503, body: errorBody("search_unavailable") }));
    await type(user, "x");
    expect(await screen.findByText(/rather than unverified results/)).toBeInTheDocument();
    expect(screen.getByText(/no fallback was used/)).toBeInTheDocument();
  });
  it("discards a malformed response instead of rendering it, and Retry re-requests", async () => {
    let n = 0;
    const { user, searches } = setup(() => (++n === 1 ? { status: 200, body: { ...searchResponse(), schema_version: "search/1", results: [{ title: "<b>x</b>" }] } } : { status: 200, body: searchResponse() }));
    await type(user, "x");
    expect(await screen.findByText("Unexpected response")).toBeInTheDocument();
    expect(screen.queryByText("<b>x</b>")).toBeNull();
    await user.click(screen.getByRole("button", { name: /try again/i }));
    await screen.findAllByTestId("result");
    expect(searches()).toHaveLength(2);
  });
});

describe("races and cancellation", () => {
  it("a late response from a superseded request never replaces newer results", async () => {
    const { user, searches } = setup((url) => {
      const q = url.searchParams.get("q");
      return q === "slow" ? { status: 200, delayMs: 200, body: searchResponse({ results: [result(1, { title: "SLOW answer" })], count: 1 }) } : { status: 200, body: searchResponse({ results: [result(2, { title: "FAST answer" })], count: 1 }) };
    });
    await type(user, "slow");
    await waitFor(() => expect(searches()).toHaveLength(1));
    await type(user, "fast");
    expect(await screen.findByText("FAST answer")).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 350));
    expect(screen.getByText("FAST answer")).toBeInTheDocument();
    expect(screen.queryByText("SLOW answer")).toBeNull();
  });
  it("aborts the in-flight request when a new search starts", async () => {
    const { user, searches } = setup((url) => (url.searchParams.get("q") === "slow" ? { status: 200, delayMs: 500, body: searchResponse() } : { status: 200, body: searchResponse() }));
    await type(user, "slow");
    await waitFor(() => expect(searches()).toHaveLength(1));
    const first = searches()[0]!.init!.signal as AbortSignal;
    await type(user, "next");
    await screen.findAllByTestId("result");
    expect(first.aborted).toBe(true);
  });
});

describe("ranking inspector", () => {
  it("explains per-arm ranks, raw scores and the RRF terms with the server's k", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse() }));
    await type(user, "x");
    const buttons = await screen.findAllByRole("button", { name: /inspect ranking/i });
    await user.click(buttons[0]!);
    const panel = await screen.findByRole("complementary", { name: /ranking inspector/i });
    expect(within(panel).getByText(/k = 60/)).toBeInTheDocument();
    expect(within(panel).getByText((1 / 61).toFixed(5))).toBeInTheDocument();
    expect(within(panel).getByText((1 / 62).toFixed(5))).toBeInTheDocument();
    expect(within(panel).getByText(/matches the sum exactly/)).toBeInTheDocument();
    expect(within(panel).getByText(/cannot be compared or turned into a percentage/)).toBeInTheDocument();
    expect(within(panel).getByText(/pinned documentation snapshot is not a live view/)).toBeInTheDocument();
    expect(within(panel).getByText(/2026-12-23 21:27:46 UTC/)).toBeInTheDocument();
    expect(within(panel).queryByText(/confidence/i)).toBeNull();
    await user.click(within(panel).getByRole("button", { name: /close inspector/i }));
    expect(screen.queryByRole("complementary", { name: /ranking inspector/i })).toBeNull();
  });
  it("keyword mode shows only the lexical arm and no fusion", async () => {
    const r = result(1, { ranking: { lexical_rank: 1, lexical_score: 9.5, vector_rank: null, vector_score: null, fused_score: null } });
    const { user } = setup(() => ({ status: 200, body: searchResponse({ retrieval: "bm25_lexical", mode_requested: "bm25", rrf_k: null, results: [r], count: 1 }) }));
    await type(user, "x");
    await user.click((await screen.findAllByRole("button", { name: /inspect ranking/i }))[0]!);
    const panel = await screen.findByRole("complementary", { name: /ranking inspector/i });
    expect(within(panel).getByText("Keyword (BM25)")).toBeInTheDocument();
    expect(within(panel).queryByText("Semantic (vector)")).toBeNull();
    expect(within(panel).queryByText(/Reciprocal rank fusion/)).toBeNull();
  });
  it("shows a missing arm as absent, with no contribution", async () => {
    const r = result(1, { ranking: { lexical_rank: null, lexical_score: null, vector_rank: 2, vector_score: 0.8, fused_score: 1 / 62 } });
    const { user } = setup(() => ({ status: 200, body: searchResponse({ results: [r], count: 1 }) }));
    await type(user, "x");
    await user.click((await screen.findAllByRole("button", { name: /inspect ranking/i }))[0]!);
    const panel = await screen.findByRole("complementary", { name: /ranking inspector/i });
    expect(within(panel).getByText(/did not return this result among its verified candidates/)).toBeInTheDocument();
  });
});

describe("accessibility regressions found by the browser audit", () => {
  it("keeps exactly one h1 after a search (the hero disappears)", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse() }));
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    await type(user, "x");
    await screen.findAllByTestId("result");
    const h1s = screen.getAllByRole("heading", { level: 1 });
    expect(h1s).toHaveLength(1);
    expect(h1s[0]).toHaveTextContent("Search results");
  });
  it("moves focus into the inspector when it opens and back to the Inspect button on close", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse() }));
    await type(user, "x");
    const buttons = await screen.findAllByRole("button", { name: /inspect ranking/i });
    await user.click(buttons[0]!);
    const panel = await screen.findByRole("complementary", { name: /ranking inspector/i });
    expect(panel.contains(document.activeElement)).toBe(true);
    await user.click(within(panel).getByRole("button", { name: /close inspector/i }));
    expect(document.activeElement).toHaveTextContent(/inspect/i);
  });
});

describe("heading structure", () => {
  it("result titles (h3) sit under an h2, never directly under the h1", async () => {
    const { user } = setup(() => ({ status: 200, body: searchResponse() }));
    await type(user, "x");
    await screen.findAllByTestId("result");
    const levels = screen.getAllByRole("heading").map((h) => Number(h.tagName[1]));
    for (let i = 1; i < levels.length; i++) expect(levels[i]! - levels[i - 1]!).toBeLessThanOrEqual(1);
  });
});


describe("documentation-only (public profile) corpus", () => {
  it("offers no issue filter, issue state or issue wording when the API reports no issue source", async () => {
    const docsOnly = { ...sourcesResponse, sources: sourcesResponse.sources.filter((s) => s.source_type === "doc_section") };
    const m = mockFetch((url) => (url.pathname === "/api/cf/sources" ? { status: 200, body: docsOnly } : url.pathname === "/api/cf/ready" ? { status: 200, body: readyResponse } : { status: 200, body: searchResponse() }));
    vi.stubGlobal("fetch", m.fn);
    render(<SearchWorkspace />);
    await screen.findByText(/763/);
    const type = screen.getByLabelText("Source type");
    expect(within(type).queryByRole("option", { name: /issues/i })).toBeNull();
    expect(screen.queryByLabelText("Issue state")).toBeNull();
    expect(document.body.textContent).not.toMatch(/issue/i);
  });
});
