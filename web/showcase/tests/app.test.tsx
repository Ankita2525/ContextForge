// Component tests: the real <App/> over a SYNTHETIC artifact served from memory (no network).
import "@testing-library/jest-dom/vitest";
import { webcrypto } from "node:crypto";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { createEngine } from "../src/engine/client";
import type { SearchResponse } from "../src/engine/core";
import { EngineContext } from "../src/engine-context";
import { LiveExamples } from "../src/ui/LiveExamples";
import { SearchPage } from "../src/ui/SearchPage";
import { buildSynthetic, memoryFetch } from "./fixture.ts";

const BASE = "http://localhost:3000/data/";
let files: Record<string, Uint8Array>;

function boot(hash = "", override?: Record<string, Uint8Array>) {
  window.location.hash = hash;
  vi.stubGlobal("fetch", memoryFetch(override ?? files, BASE));
  return render(<App />);
}
async function ready() {
  await screen.findByTestId("snapshot-facts", undefined, { timeout: 4000 });
}
const box = () => screen.getByRole("searchbox", { name: "Search query" });

beforeEach(() => {
  vi.stubGlobal("crypto", webcrypto);
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
  files = buildSynthetic().files;
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("snapshot search app", () => {
  it("shows loading, then labels the mode, version, sources, times and scope", async () => {
    boot();
    expect(screen.getByRole("status")).toBeInTheDocument();
    await ready();
    const facts = screen.getByTestId("snapshot-facts").textContent ?? "";
    expect(facts).toContain("4 documentation sections from 3 pages");
    expect(facts).toContain("1111111"); // pinned commit prefix of source A
    expect(facts).toContain("index built 2026-02-01 00:00 UTC");
    expect(screen.getAllByText(/Snapshot search/).length).toBeGreaterThan(0);
    expect(screen.getByText(/no database, no permission check and no live service/)).toBeInTheDocument();
  });

  it("presents the product purpose, three destinations and a clearly scoped public demo", async () => {
    boot();
    await ready();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(/Find the right.*engineering knowledge/);
    expect(screen.getByText(/This is a fixed snapshot, not live upstream data/)).toBeInTheDocument();
    expect(screen.getByText(/Searching 4 sections of/)).toBeInTheDocument();
    const nav = within(screen.getByRole("navigation", { name: "Primary" }));
    expect(nav.getByRole("link", { name: "Search" })).toHaveAttribute("aria-current", "page");
    expect(nav.getByRole("link", { name: "Architecture" })).toHaveAttribute("href", "#/architecture");
    expect(nav.getByRole("link", { name: "Evidence" })).toHaveAttribute("href", "#/workspace");
    const repo = within(screen.getByRole("banner")).getByRole("link", { name: /GitHub/ });
    expect(repo).toHaveAttribute("href", "https://github.com/Ankita2525/ContextForge");
    expect(repo).toHaveAttribute("target", "_blank");
    expect(repo.getAttribute("rel")).toContain("noopener");
    // the public/local split is stated in plain words, next to what each side does
    expect(screen.getByText("This public demo")).toBeInTheDocument();
    expect(screen.getByText("Full system · tested locally")).toBeInTheDocument();
    expect(screen.getByText(/Semantic and hybrid ranking need a model and a service/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /How it works/ })).toHaveAttribute("href", "#/architecture");
  });

  it("home examples show what the engine actually finds in this snapshot, nothing canned", async () => {
    boot();
    await ready();
    // In the synthetic snapshot only one section contains "request"; the real engine therefore returns exactly that one.
    const rows = await screen.findAllByTestId("example-result");
    expect(rows).toHaveLength(1);
    expect(within(rows[0]!).getByRole("heading", { level: 3 }).textContent).toBe("Widgets › Errors");
    expect(screen.getByRole("group", { name: "Example questions" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /See all 1 results/ })).toBeInTheDocument();
  });

  it("an example with no match says so and shows nothing in its place", async () => {
    vi.stubGlobal("fetch", memoryFetch(files, BASE));
    const engine = createEngine(BASE, { forceMainThread: true });
    const info = await engine.init();
    render(<EngineContext.Provider value={{ engine, info }}><LiveExamples examples={["zzzqqqxxx"]} onOpen={() => undefined} /></EngineContext.Provider>);
    expect(await screen.findByTestId("example-empty")).toHaveTextContent("No section in this snapshot matches “zzzqqqxxx”");
    expect(screen.queryAllByTestId("example-result")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: /See all/ })).toBeNull();
    engine.dispose();
  });

  it("an example runs the real engine, highlights terms, links the pinned source and opens all results", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("fetch", memoryFetch(files, BASE));
    const engine = createEngine(BASE, { forceMainThread: true });
    const info = await engine.init();
    const onOpen = vi.fn();
    render(<EngineContext.Provider value={{ engine, info }}><LiveExamples examples={["widget colour", "gadget"]} onOpen={onOpen} /></EngineContext.Provider>);
    const first = await screen.findAllByTestId("example-result");
    expect(within(first[0]!).getByRole("heading", { level: 3 }).textContent).toBe("Widgets › Overview");
    expect(first[0]!.querySelectorAll("mark").length).toBeGreaterThan(0);
    expect(within(first[0]!).getByRole("link", { name: /Open source on GitHub/ }).getAttribute("href")).toBe(`https://github.com/alpha/docs/blob/${"1".repeat(40)}/docs/tutorial/widgets.md`);
    await user.click(screen.getByRole("button", { name: "gadget" }));
    expect(screen.getByRole("button", { name: "gadget" })).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(screen.getAllByTestId("example-result").some((r) => (r.textContent ?? "").includes("Gadgets › Devices"))).toBe(true));
    await user.click(screen.getByRole("button", { name: /See all \d+ results/ }));
    expect(onOpen).toHaveBeenCalledWith("gadget");
    engine.dispose();
  });

  it("keeps the launch screen focused while allowing filters before a real search", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    const toggle = screen.getByRole("button", { name: "Filters" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByLabelText("Source")).not.toBeVisible();
    await user.click(toggle);
    expect(screen.getByLabelText("Source")).toBeVisible();
    await user.selectOptions(screen.getByLabelText("Source"), "beta/site");
    expect(screen.getByRole("button", { name: /Hide filters/ })).toHaveTextContent("active");
    await user.type(box(), "gadget widget{Enter}");
    await waitFor(() => expect(screen.getAllByTestId("result").every((r) => /Gadgets/.test(r.textContent ?? ""))).toBe(true));
    expect(screen.getByLabelText("Source")).toBeVisible();
    expect(screen.getByLabelText("Source")).toHaveValue("beta/site");
    expect(window.location.hash).toContain("source=beta");
  });

  it("returns to the product homepage when the brand is clicked after a query", async () => {
    window.location.hash = "#/";
    const user = userEvent.setup();
    boot();
    await ready();
    await user.type(box(), "widget{Enter}");
    await screen.findAllByTestId("result");
    await user.click(screen.getByRole("link", { name: /^ContextForge$/ }));
    await waitFor(() => expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(/Find the right/));
    expect(box()).toHaveValue("");
    expect(screen.queryByTestId("result")).not.toBeInTheDocument();
  });

  it("answers a typed query with ranked, highlighted, provenance-linked results", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    await user.type(box(), "widget colour{Enter}");
    const items = await screen.findAllByTestId("result");
    expect(within(items[0]!).getByRole("heading", { level: 3 }).textContent).toBe("Widgets › Overview");
    expect(items[0]!.querySelectorAll("mark").length).toBeGreaterThan(0);
    expect(screen.getByTestId("summary").textContent).toMatch(/matching sections?/);
    const link = within(items[0]!).getByRole("link", { name: /Open source on GitHub/ });
    expect(link.getAttribute("href")).toBe(`https://github.com/alpha/docs/blob/${"1".repeat(40)}/docs/tutorial/widgets.md`);
    expect(link.getAttribute("rel")).toBe("noopener noreferrer nofollow");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(window.location.hash).toContain("q=widget+colour");
  });

  it("renders document text as text: markup in a section never becomes elements", async () => {
    const user = userEvent.setup();
    const { container } = boot();
    await ready();
    await user.type(box(), "palette{Enter}");
    const card = await screen.findByTestId("result");
    expect(container.querySelector("script")).toBeNull();
    expect(card.querySelector("b, script, img")).toBeNull();
    expect(card.textContent).toContain("<b>not markup</b>");
    expect(card.textContent).toContain("<script>alert(1)</script>");
  });

  it("explains an empty result and a stop-word-only query", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    await user.type(box(), "zzzqqqxxx{Enter}");
    expect(await screen.findByTestId("no-results")).toHaveTextContent(/None of the analysed terms occur/);
    await user.clear(box());
    await user.type(box(), "the of and{Enter}");
    await waitFor(() => expect(screen.getByTestId("no-results")).toHaveTextContent(/only very common words/));
  });

  it("filters by source and by section, and clears the area when the source changes", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    await user.type(box(), "gadget widget{Enter}");
    await screen.findAllByTestId("result");
    await user.selectOptions(screen.getByLabelText("Source"), "beta/site");
    await waitFor(() => expect(screen.getAllByTestId("result").every((r) => /Gadgets/.test(r.textContent ?? ""))).toBe(true));
    const area = screen.getByLabelText("Section of the docs") as HTMLSelectElement;
    expect([...area.options].map((o) => o.value)).toEqual(["", "beta/site/guide"]);
    await user.selectOptions(screen.getByLabelText("Source"), "");
    await user.selectOptions(screen.getByLabelText("Section of the docs"), "alpha/docs/tutorial");
    await waitFor(() => expect(screen.getAllByTestId("result").length).toBe(2)); // both tutorial sections mention widgets
    await user.selectOptions(screen.getByLabelText("Section of the docs"), "alpha/docs/advanced");
    expect(await screen.findByTestId("no-results")).toBeInTheDocument(); // the colours page has no gadget/widget text
    await user.selectOptions(screen.getByLabelText("Section of the docs"), "alpha/docs/tutorial");
    await screen.findAllByTestId("result");
    expect(window.location.hash).toContain("area=alpha");
  });

  it("opens an inspector whose score equals the card's score and lists every matched term", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    await user.type(box(), "widget colour{Enter}");
    const first = (await screen.findAllByTestId("result"))[0]!;
    const cardScore = /score ([\d.]+)/.exec(first.textContent ?? "")![1]!;
    await user.click(within(first).getByRole("button", { name: /Inspect ranking/ }));
    const score = await screen.findByTestId("inspector-score");
    expect(score.textContent).toBe(cardScore);
    const rows = within(screen.getByTestId("breakdown")).getAllByRole("row").length - 1;
    expect(rows).toBeGreaterThanOrEqual(2);
    await user.click(screen.getByRole("button", { name: "Close inspector" }));
    expect(screen.queryByTestId("inspector")).toBeNull();
  });

  it("supports the keyboard: / focuses the box, Escape clears it", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    await user.keyboard("/");
    expect(box()).toHaveFocus();
    await user.type(box(), "widget{Enter}");
    await screen.findAllByTestId("result");
    await user.keyboard("{Escape}");
    expect((box() as HTMLInputElement).value).toBe("");
    await waitFor(() => expect(screen.queryAllByTestId("result").length).toBe(0));
  });

  it("restores a search from the URL hash (shareable permalink)", async () => {
    boot("#/?q=gadget&source=beta%2Fsite");
    await ready();
    expect((box() as HTMLInputElement).value).toBe("gadget");
    expect((await screen.findAllByTestId("result")).length).toBe(1);
  });

  it("never offers semantic or hybrid modes, and says why", async () => {
    boot();
    await ready();
    expect(screen.queryByRole("radio", { name: /hybrid|semantic|vector/i })).toBeNull();
    expect(screen.getByText(/Semantic and hybrid ranking need a model and a service/)).toBeInTheDocument();
  });
});

describe("pages and theme", () => {
  it("keeps one stable search route that behaves like the home search", async () => {
    const user = userEvent.setup();
    boot("#/search?q=widget");
    await ready();
    expect((await screen.findAllByTestId("result")).length).toBeGreaterThan(0);
    expect(screen.getByRole("heading", { level: 1, name: "Search documentation" })).toBeInTheDocument();
    await user.clear(box());
    await user.type(box(), "gadget{Enter}");
    await waitFor(() => expect(window.location.hash).toContain("#/search?q=gadget"));
    expect(within(screen.getByRole("navigation", { name: "Primary" })).getByRole("link", { name: "Search" })).toHaveAttribute("aria-current", "page");
  });

  it("names each page in the browser tab", async () => {
    boot("#/ranking");
    await ready();
    expect(document.title).toBe("Ranking quality · ContextForge");
    cleanup();
    boot("#/");
    await ready();
    expect(document.title).toContain("Snapshot search");
  });

  it("puts the evidence behind one nav item, summarised as four findings", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    const nav = within(screen.getByRole("navigation", { name: "Primary" }));
    await user.click(nav.getByRole("link", { name: "Evidence" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Evidence" })).toBeInTheDocument();
    expect(nav.getByRole("link", { name: "Evidence" })).toHaveAttribute("aria-current", "page");
    expect(within(screen.getByRole("list", { name: "Key findings" })).getAllByRole("listitem")).toHaveLength(4);
    expect(screen.getByText("results served during an outage")).toBeInTheDocument();
    expect(screen.getByText(/5 requests failed closed \(HTTP 503\)/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /full evidence report/ })).toHaveAttribute("href", "#/evidence");
  });

  it("shows focused evidence in each section, with the full tables one click away", async () => {
    const user = userEvent.setup();
    boot("#/ranking");
    await ready();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Ranking quality");
    expect(screen.getByRole("meter", { name: "Hybrid" })).toBeInTheDocument();
    expect(screen.getByTestId("frozen-eval")).not.toBeVisible();
    await user.click(screen.getByText("Full numbers by split"));
    expect(screen.getByTestId("frozen-eval")).toBeVisible();
    expect(screen.queryByTestId("dist-load")).not.toBeInTheDocument();
    const tabs = within(screen.getByRole("navigation", { name: "Evidence sections" }));
    expect(tabs.getByRole("link", { name: "Ranking" })).toHaveAttribute("aria-current", "page");
    await user.click(tabs.getByRole("link", { name: "Reliability" }));
    expect(await screen.findByTestId("dist-load")).not.toBeVisible();
    expect(screen.getByText(/5 requests failed closed \(HTTP 503\)/)).toBeVisible();
    expect(screen.getByText(/not a high-availability claim/)).toBeVisible();
    expect(screen.queryByTestId("frozen-eval")).not.toBeInTheDocument();
    await user.click(tabs.getByRole("link", { name: "Sources" }));
    expect(await screen.findByTestId("snapshot-table")).toBeVisible();
    expect(screen.getByText(/Browse the \d+ documentation areas/)).toBeInTheDocument();
    expect(screen.queryByTestId("dist-load")).not.toBeInTheDocument();
  });

  it("keeps the architecture focused while providing a link to the complete engineering evidence", async () => {
    const user = userEvent.setup();
    boot("#/architecture");
    await ready();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Architecture");
    expect(screen.getByRole("heading", { name: "Public browser demo" })).toBeInTheDocument();
    expect(screen.queryByTestId("frozen-eval")).not.toBeInTheDocument();
    expect(screen.queryByTestId("dist-load")).not.toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Full engineering evidence" }));
    expect(await screen.findByTestId("frozen-eval")).toBeInTheDocument();
    expect(screen.getByTestId("dist-load")).toBeInTheDocument();
  });

  it("after a search, states the ranking mode in one line and keeps the filters in view", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    await user.type(box(), "widget{Enter}");
    await screen.findAllByTestId("result");
    expect(screen.getByText(/Keyword ranking \(BM25F\) over a fixed snapshot/)).toBeInTheDocument();
    expect(screen.getByText(/run in the full local system only/)).toBeInTheDocument();
    expect(screen.getByLabelText("Source")).toBeVisible();
    expect(screen.queryByText("Example queries")).toBeNull();
    expect(screen.queryByRole("button", { name: "Filters" })).toBeNull(); // filters are always shown with results
  });

  it("an empty result offers example searches that run for real", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    await user.type(box(), "zzzqqqxxx{Enter}");
    const empty = await screen.findByTestId("no-results");
    const chips = within(empty).getAllByRole("button");
    expect(chips.map((c) => c.textContent)).toEqual(expect.arrayContaining(["CORS preflight request", "how do I run background tasks", "efficient k-NN filtering"]));
    await user.click(within(empty).getByRole("button", { name: "response_model_exclude_unset" }));
    expect(box()).toHaveValue("response_model_exclude_unset");
    expect(window.location.hash).toContain("q=response_model_exclude_unset");
  });

  it("Evidence renders the measured numbers with their qualifiers", async () => {
    boot("#/evidence");
    await ready();
    expect(screen.getByTestId("browser-eval")).toHaveTextContent("0.500");
    expect(screen.getByRole("heading", { name: "Public browser demo" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Full system · tested locally" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Held-out relevance comparison" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Hybrid throughput comparison" })).toBeInTheDocument();
    expect(screen.getByText(/no difference between the two engines is established/)).toBeInTheDocument();
    expect(screen.getByText(/hybrid superiority is not established/)).toBeInTheDocument();
    expect(screen.getByTestId("dist-load")).toHaveTextContent("Three OpenSearch nodes");
    expect(screen.getByText(/not.*a high-availability claim|This is not a high-availability claim/)).toBeInTheDocument();
    expect(screen.getByTestId("snapshot-table")).toHaveTextContent("snapshot-v1-");
  });
  it("Notices shows each source's attribution and the shipped notice text", async () => {
    boot("#/notices");
    await ready();
    expect(screen.getByText("Synthetic attribution A.")).toBeInTheDocument();
    expect(await screen.findByLabelText("Notice file contents")).toHaveTextContent("Synthetic notices");
    expect(screen.getAllByRole("link", { name: /upstream licence file/ })[0]!.getAttribute("href")).toMatch(/^https:\/\/github\.com\//);
  });
  it("theme toggle sets, persists and clears the explicit theme", async () => {
    const user = userEvent.setup();
    boot();
    await ready();
    await user.click(screen.getByRole("button", { name: "Dark" }));
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(localStorage.getItem("cf-theme")).toBe("dark");
    expect(screen.getByRole("button", { name: "Dark" })).toHaveAttribute("aria-pressed", "true");
    await user.click(screen.getByRole("button", { name: "System" }));
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
    expect(localStorage.getItem("cf-theme")).toBeNull();
  });
});

describe("ranking inspector placement and focus", () => {
  // jsdom's default 1024 px window already matches the narrow query; both layouts are stubbed explicitly so neither depends on it.
  const screenIs = (matches: boolean) => vi.stubGlobal("matchMedia", (query: string) => ({ matches, media: query, addEventListener: () => undefined, removeEventListener: () => undefined }));
  const narrow = () => screenIs(true);

  it("on a narrow screen opens as a modal sheet: focus moves in and stays in, Escape closes, focus returns", async () => {
    narrow();
    const user = userEvent.setup();
    boot("#/?q=widget%20colour");
    await ready();
    const first = (await screen.findAllByTestId("result"))[0]!;
    const button = within(first).getByRole("button", { name: /Inspect ranking/ });
    await user.click(button);
    const dialog = await screen.findByRole("dialog", { name: "Ranking inspector" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    await waitFor(() => expect(within(dialog).getByRole("heading", { name: "Ranking inspector" })).toHaveFocus());
    for (let i = 0; i < 8; i++) {
      await user.tab();
      expect(dialog.contains(document.activeElement)).toBe(true);
    }
    for (let i = 0; i < 8; i++) {
      await user.tab({ shift: true });
      expect(dialog.contains(document.activeElement)).toBe(true);
    }
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByTestId("inspector")).toBeNull();
    await waitFor(() => expect(button).toHaveFocus());
  });

  it("on a narrow screen the backdrop and the close button also dismiss it", async () => {
    narrow();
    const user = userEvent.setup();
    boot("#/?q=widget");
    await ready();
    const open = async () => user.click(within((await screen.findAllByTestId("result"))[0]!).getByRole("button", { name: /Inspect ranking/ }));
    await open();
    await user.click(screen.getByRole("button", { name: "Close inspector" }));
    expect(screen.queryByTestId("inspector")).toBeNull();
    await open();
    const backdrop = screen.getByRole("dialog").parentElement!;
    await user.click(backdrop);
    expect(screen.queryByTestId("inspector")).toBeNull();
  });

  it("on a wide screen it is a side panel (not a dialog) and still receives focus", async () => {
    screenIs(false);
    const user = userEvent.setup();
    boot("#/?q=widget");
    await ready();
    await user.click(within((await screen.findAllByTestId("result"))[0]!).getByRole("button", { name: /Inspect ranking/ }));
    expect(await screen.findByRole("complementary", { name: "Ranking inspector" })).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(screen.getByRole("heading", { name: "Ranking inspector" })).toHaveFocus());
    await user.keyboard("{Escape}");
    expect(screen.queryByTestId("inspector")).toBeNull();
  });
});

describe("failure states (no fallback data, ever)", () => {
  it("suppresses prior results during a new request and after a failure, then recovers", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("fetch", memoryFetch(files, BASE));
    const engine = createEngine(BASE, { forceMainThread: true });
    const info = await engine.init();
    const actual = engine.search.bind(engine);
    let reject!: (error: Error) => void;
    const pending = new Promise<SearchResponse>((_, fail) => { reject = fail; });
    vi.spyOn(engine, "search").mockImplementation(req => req.query === "gadget" ? pending : actual(req));
    render(<EngineContext.Provider value={{ engine, info }}><SearchPage params={new URLSearchParams("q=widget")} /></EngineContext.Provider>);
    expect((await screen.findAllByTestId("result")).length).toBeGreaterThan(0);
    await user.clear(box());
    await user.type(box(), "gadget{Enter}");
    await waitFor(() => expect(screen.queryAllByTestId("result")).toHaveLength(0));
    expect(screen.getByTestId("live-status")).toHaveTextContent("Searching snapshot");
    await act(async () => reject(new Error("synthetic worker failure")));
    expect(await screen.findByRole("alert")).toHaveTextContent("Search failed");
    expect(screen.queryAllByTestId("result")).toHaveLength(0);
    await user.clear(box());
    await user.type(box(), "widget{Enter}");
    expect((await screen.findAllByTestId("result")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("a missing data file shows an alert and no search box", async () => {
    const { files: f, manifest } = buildSynthetic();
    const { [manifest.files.index.name]: _gone, ...rest } = f;
    boot("", rest);
    const alert = await screen.findByRole("alert", undefined, { timeout: 4000 });
    expect(alert).toHaveTextContent("Snapshot unavailable");
    expect(alert).toHaveTextContent(/could not be downloaded/);
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
  it("a tampered file is refused with an integrity message", async () => {
    const { files: f, manifest } = buildSynthetic();
    const bad = f[manifest.files.docs.name]!.slice();
    bad[10] = bad[10]! ^ 0xff;
    boot("", { ...f, [manifest.files.docs.name]: bad });
    expect(await screen.findByRole("alert", undefined, { timeout: 4000 })).toHaveTextContent(/failed its integrity checks/);
    expect(screen.queryAllByTestId("result").length).toBe(0);
  });
  it("without WebCrypto the page says so and loads nothing", async () => {
    vi.stubGlobal("fetch", memoryFetch(files, BASE));
    vi.stubGlobal("crypto", undefined);
    window.location.hash = "";
    render(<App />);
    expect(await screen.findByRole("alert", undefined, { timeout: 4000 })).toHaveTextContent(/cannot verify file integrity/);
  });
  it("retry re-downloads and recovers", async () => {
    const user = userEvent.setup();
    const { files: f, manifest } = buildSynthetic();
    const { [manifest.files.index.name]: gone, ...rest } = f;
    boot("", rest);
    await screen.findByRole("alert", undefined, { timeout: 4000 });
    vi.stubGlobal("fetch", memoryFetch({ ...rest, [manifest.files.index.name]: gone! }, BASE));
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await ready();
    expect(box()).toBeInTheDocument();
  });
});

describe("SourceLink", () => {
  it.each([
    "javascript:alert(1)", "http://github.com/a/b/blob/" + "1".repeat(40) + "/x.md", "https://evil.example/a/b/blob/" + "1".repeat(40) + "/x.md",
    "https://github.com/a/b/blob/main/x.md", "https://github.com.evil.example/a/b/blob/" + "1".repeat(40) + "/x.md", "https://user:pw@github.com/a/b/blob/" + "1".repeat(40) + "/x.md",
    "data:text/html,<script>alert(1)</script>", "",
  ])("never becomes an anchor: %s", async (url) => {
    const { SourceLink } = await import("../src/ui/SourceLink");
    const { container } = render(<SourceLink url={url} />);
    expect(container.querySelector("a")).toBeNull();
    expect(container.textContent).toMatch(/withheld/);
  });
});
