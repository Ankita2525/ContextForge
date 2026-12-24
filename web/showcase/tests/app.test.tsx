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
  it("Evidence renders the measured numbers with their qualifiers", async () => {
    boot("#/evidence");
    await ready();
    expect(screen.getByTestId("browser-eval")).toHaveTextContent("0.500");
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
