import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SandboxWorkspace, diffBaseline } from "@/components/SandboxWorkspace";
import { TOKEN, VERIFIED, contextResponse, errorBody, mockFetch, result, searchResponse, type Route } from "./fixtures/data";

const TOKEN_B = "cfs_" + "Ab3-_".repeat(8) + "xyz";
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); sessionStorage.clear(); });

const sb = (n: number, over = {}) => result(n, { source_id: `sandbox_doc:eng/doc${n}`, source_type: "sandbox_doc", source_url: `https://sandbox.contextforge.invalid/acme-eng/eng/doc${n}`, title: `Synthetic doc ${n}`, repo: null, ...over });
const sbSearch = (rs: ReturnType<typeof sb>[]) => searchResponse({ scope: "sandbox", results: rs, count: rs.length }, 0);

function setup(config: { sandboxEnabled: boolean; profile: string }, route: Route = () => ({ status: 200, body: sbSearch([sb(1)]) })) {
  const m = mockFetch((url, init) => {
    if (url.pathname === "/api/cf/config") return { status: 200, body: config };
    return route(url, init);
  });
  vi.stubGlobal("fetch", m.fn);
  const user = userEvent.setup();
  const view = render(<SandboxWorkspace />);
  const calls = () => m.calls.filter((c) => c.url.pathname !== "/api/cf/config");
  return { user, m, calls, view };
}
const enabled = { sandboxEnabled: true, profile: "local" };
const tokenInput = (id: "A" | "B") => screen.getByLabelText(`Demo token for session ${id}`) as HTMLInputElement;
async function enter(user: ReturnType<typeof userEvent.setup>, id: "A" | "B", t: string) {
  await user.click(tokenInput(id));
  await user.paste(t);
}
const header = (c: { init: RequestInit | undefined }) => (c.init?.headers as Record<string, string>)["x-cf-demo-token"];

describe("availability", () => {
  it("is explained as disabled unless the server enables it, and sends nothing", async () => {
    const { calls } = setup({ sandboxEnabled: false, profile: "local" });
    expect(await screen.findByText(/not enabled on this server/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/Demo token/)).toBeNull();
    expect(calls()).toHaveLength(0);
  });
  it("labels everything as synthetic and local and independent of the public dataset", async () => {
    setup(enabled);
    expect(await screen.findByText(/Everything here is synthetic and local/)).toBeInTheDocument();
    expect(screen.getByText(/independent of the public dataset/)).toBeInTheDocument();
    expect(screen.getByText(/never runs commands and cannot mint, change or impersonate/)).toBeInTheDocument();
  });
});

describe("token handling", () => {
  it("uses password inputs and keeps the token out of the URL, body, DOM text and web storage", async () => {
    const { user, calls } = setup(enabled);
    await screen.findByText(/Synthetic enterprise sandbox/);
    expect(tokenInput("A").type).toBe("password");
    expect(tokenInput("A")).toHaveAttribute("autocomplete", "off");
    await enter(user, "A", TOKEN);
    await user.type(screen.getByLabelText("Sandbox query"), "scheduler");
    await user.click(screen.getByRole("button", { name: "Search as A" }));
    await screen.findAllByTestId("sandbox-result");
    const c = calls()[0]!;
    expect(c.url.pathname).toBe("/api/cf/sandbox/search");
    expect(c.url.toString()).not.toContain(TOKEN);
    expect(c.init?.body).toBeUndefined();
    expect(header(c)).toBe(TOKEN);
    expect(document.body.textContent).not.toContain(TOKEN);
    // The only place the secret may live is the password inputs the operator typed it into.
    const holders = [...document.querySelectorAll("*")].filter((el) => [...el.attributes].some((a) => a.value.includes(TOKEN)));
    expect(holders.every((el) => el instanceof HTMLInputElement && el.type === "password")).toBe(true);
    expect(JSON.stringify({ ...localStorage })).not.toContain(TOKEN);
    expect(JSON.stringify({ ...sessionStorage })).not.toContain(TOKEN);
    expect(window.location.href).not.toContain(TOKEN);
  });
  it("shape-checks tokens without echoing them and blocks searching with a malformed one", async () => {
    const { user, calls } = setup(enabled);
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", "not-a-token");
    expect(screen.getAllByText("does not look like a demo token").length).toBe(1);
    await user.type(screen.getByLabelText("Sandbox query"), "x");
    expect(screen.getByRole("button", { name: "Search as A" })).toBeDisabled();
    expect(calls()).toHaveLength(0);
  });
  it("a rejected (revoked/expired) token produces a clear message and is wiped", async () => {
    const { user } = setup(enabled, () => ({ status: 401, body: errorBody("unauthenticated", "authentication required") }));
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", TOKEN);
    await user.type(screen.getByLabelText("Sandbox query"), "x");
    await user.click(screen.getByRole("button", { name: "Search as A" }));
    expect(await screen.findByText("Authentication required")).toBeInTheDocument();
    await waitFor(() => expect(tokenInput("A").value).toBe(""));
    expect(screen.getByRole("button", { name: "Search as A" })).toBeDisabled();
  });
  it("Clear token wipes it, and a pagehide (reload/close/navigation) wipes every session", async () => {
    const { user } = setup(enabled);
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", TOKEN);
    await enter(user, "B", TOKEN_B);
    await user.click(within(screen.getByRole("region", { name: "Session A" })).getByRole("button", { name: "Clear token" }));
    expect(tokenInput("A").value).toBe("");
    expect(tokenInput("B").value).toBe(TOKEN_B);
    act(() => { window.dispatchEvent(new Event("pagehide")); });
    expect(tokenInput("B").value).toBe("");
  });
  it("unmounting (client navigation) discards the token: a remount starts empty", async () => {
    const { user, view } = setup(enabled);
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", TOKEN);
    view.unmount();
    render(<SandboxWorkspace />);
    await screen.findByText(/Synthetic enterprise sandbox/);
    expect(tokenInput("A").value).toBe("");
  });
});

describe("personas, independence and before/after", () => {
  it("keeps two sessions' requests, results and errors independent", async () => {
    const { user, calls } = setup(enabled, (_u, init) => {
      const t = (init?.headers as Record<string, string>)["x-cf-demo-token"];
      return t === TOKEN ? { status: 200, body: sbSearch([sb(1), sb(2)]) } : { status: 401, body: errorBody("unauthenticated") };
    });
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", TOKEN);
    await enter(user, "B", TOKEN_B);
    await user.type(screen.getByLabelText("Sandbox query"), "queue");
    await user.click(screen.getByRole("button", { name: "Search as both" }));
    const a = screen.getByRole("region", { name: "Session A" });
    await within(a).findAllByTestId("sandbox-result");
    expect(within(a).getAllByTestId("sandbox-result")).toHaveLength(2);
    const b = screen.getByRole("region", { name: "Session B" });
    expect(await within(b).findByText("Authentication required")).toBeInTheDocument();
    expect(tokenInput("A").value).toBe(TOKEN); // B's rejection did not touch A
    expect(tokenInput("B").value).toBe("");
    expect(calls().map(header).sort()).toEqual([TOKEN, TOKEN_B].sort());
  });
  it("captures a 'before' snapshot and shows what changed after the operator changes data", async () => {
    let round = 0;
    const { user } = setup(enabled, () => {
      round += 1;
      return { status: 200, body: round === 1 ? sbSearch([sb(1), sb(2), sb(3)]) : sbSearch([sb(2, { rank: 1 }), sb(3, { version_seq: 2, rank: 2 }), sb(4, { rank: 3 })]) };
    });
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", TOKEN);
    await user.type(screen.getByLabelText("Sandbox query"), "queue");
    await user.click(screen.getByRole("button", { name: "Search as A" }));
    const a = screen.getByRole("region", { name: "Session A" });
    await within(a).findAllByTestId("sandbox-result");
    await user.click(within(a).getByRole("button", { name: /capture as “before”/i }));
    await user.click(screen.getByRole("button", { name: "Search as A" }));
    const diff = await within(a).findByTestId("diff");
    const rows = within(diff).getAllByRole("row").slice(1).map((r) => [within(r).getAllByRole("cell")[0]!.textContent, within(r).getAllByRole("cell")[1]!.textContent]);
    expect(rows.map((r) => r[1])).toEqual(["moved", "new version", "new", "not returned now"]);
    expect(within(a).getByText(/deliberately does not say which/)).toBeInTheDocument();
  });
  it("shows empty results without implying anything about hidden documents", async () => {
    const { user } = setup(enabled, () => ({ status: 200, body: sbSearch([]) }));
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", TOKEN);
    await user.type(screen.getByLabelText("Sandbox query"), "secret");
    await user.click(screen.getByRole("button", { name: "Search as A" }));
    expect(await screen.findByText(/No results does not prove a document exists/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/hidden count|\b\d+ (hidden|denied|suppressed)/i);
  });
  it("synthetic .invalid URLs are non-navigable labels", async () => {
    const { user } = setup(enabled);
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", TOKEN);
    await user.type(screen.getByLabelText("Sandbox query"), "x");
    await user.click(screen.getByRole("button", { name: "Search as A" }));
    const card = await screen.findByTestId("sandbox-result");
    expect(within(card).queryByRole("link")).toBeNull();
    expect(within(card).getByText(/Synthetic source label \(not a real link\)/)).toBeInTheDocument();
    expect(within(card).getByText("Synthetic")).toBeInTheDocument();
  });
  it("the walkthrough refers only to the operator CLI and has no executable controls", async () => {
    setup(enabled);
    const w = await screen.findByText(/Walkthrough/);
    const section = w.closest("details")!;
    expect(section.textContent).toContain("contextforge session issue");
    expect(section.textContent).toContain("contextforge access member-remove");
    expect(section.querySelectorAll("button, form, input")).toHaveLength(0);
  });
});

describe("credential changes clear prior evidence", () => {
  it("clearing or replacing A removes its results and baseline without changing B", async () => {
    const { user } = setup(enabled);
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", TOKEN);
    await enter(user, "B", TOKEN_B);
    await user.type(screen.getByLabelText("Sandbox query"), "scheduler");
    await user.click(screen.getByRole("button", { name: "Search as both" }));
    const a = screen.getByRole("region", { name: "Session A" });
    const b = screen.getByRole("region", { name: "Session B" });
    await within(a).findByTestId("sandbox-result");
    await within(b).findByTestId("sandbox-result");
    await user.click(within(a).getByRole("button", { name: /capture as/i }));
    await user.click(within(a).getByRole("button", { name: "Clear token" }));
    expect(within(a).queryByTestId("sandbox-result")).toBeNull();
    expect(within(a).queryByTestId("diff")).toBeNull();
    expect(within(b).getByTestId("sandbox-result")).toBeInTheDocument();
    expect(tokenInput("B")).toHaveValue(TOKEN_B);
  });

  it("discards a late response from a replaced token", async () => {
    let finish!: (value: { status: number; body: unknown }) => void;
    const { user } = setup(enabled, () => new Promise((resolve) => { finish = resolve; }));
    await screen.findByText(/Synthetic enterprise sandbox/);
    await enter(user, "A", TOKEN);
    await user.type(screen.getByLabelText("Sandbox query"), "scheduler");
    await user.click(screen.getByRole("button", { name: "Search as A" }));
    await user.clear(tokenInput("A"));
    await enter(user, "A", TOKEN_B);
    await act(async () => finish({ status: 200, body: sbSearch([sb(1)]) }));
    expect(screen.queryByTestId("sandbox-result")).toBeNull();
    expect(tokenInput("A")).toHaveValue(TOKEN_B);
  });
});

describe("context evidence in the sandbox", () => {
  it("sends the session token only as a header, with a validated body", async () => {
    const { user, calls } = setup(enabled, () => ({ status: 200, body: contextResponse({ scope: "sandbox" }) }));
    await screen.findByText(/Synthetic enterprise sandbox/);
    await user.click(screen.getByRole("tab", { name: "Context evidence" }));
    const input = screen.getAllByLabelText("Demo token for session A").find((e) => (e as HTMLElement).id.startsWith("ctx-tok"))!;
    await user.click(input);
    await user.paste(TOKEN);
    const panel = input.closest("div[style]")!.parentElement!;
    await user.type(within(panel as HTMLElement).getAllByLabelText("Query")[0]!, "scheduler");
    await user.click(within(panel as HTMLElement).getAllByRole("button", { name: /fetch evidence/i })[0]!);
    await screen.findAllByTestId("evidence");
    const c = calls().find((x) => x.url.pathname === "/api/cf/sandbox/context")!;
    expect(header(c)).toBe(TOKEN);
    expect(String(c.init?.body)).not.toContain(TOKEN);
    expect(document.body.textContent).not.toContain(TOKEN);
  });
});

describe("diffBaseline", () => {
  it("classifies unchanged, moved, new version, new and not-returned", () => {
    const base = { at: VERIFIED, items: [1, 2, 3, 4].map((n) => ({ source_id: `s${n}`, version_seq: 1, rank: n, title: `t${n}` })) };
    const now = searchResponse({ results: [result(1, { source_id: "s1", rank: 1 }), result(3, { source_id: "s3", rank: 2 }), result(2, { source_id: "s2", rank: 3, version_seq: 2 }), result(9, { source_id: "s9", rank: 4 })] }, 0);
    expect(diffBaseline(base, now).map((d) => [d.source_id, d.change])).toEqual([["s1", "unchanged"], ["s3", "moved"], ["s2", "new version"], ["s9", "new"], ["s4", "not returned now"]]);
  });
});

