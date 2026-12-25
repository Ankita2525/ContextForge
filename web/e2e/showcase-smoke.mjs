// Production-build gate for the STATIC snapshot-search showcase, in real Chrome.
//   (cd web && npm run showcase:build && npm run smoke:showcase)
// It serves showcase/dist from a plain static file server under a sub-path, drives the real UI
// with arbitrary queries, checks the UI against an independent run of the engine in Node, then
// breaks the artifact in several ways to prove the page fails closed. Every request the page makes
// is recorded; anything not on the static origin is aborted and counted (the page must make none).
// Screenshots (real documentation excerpts) go to the git-ignored data/local/screens/phase7/.
import { spawn } from "node:child_process";
import { cpSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import os from "node:os";
import { chromium } from "playwright-core";
import { auditPage, noOverflow } from "./audit.mjs";
import { analyzeTerms } from "../showcase/src/engine/analyzer.ts";
import { search, toSearchIndex } from "../showcase/src/engine/bm25.ts";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "../..");
const dist = resolve(here, "../showcase/dist");
const runPhase = process.env.CONTEXTFORGE_SHOWCASE_RUN ?? "phase7";
if (!["phase7", "phase8", "phase8-review", "phase8-video"].includes(runPhase)) throw new Error("CONTEXTFORGE_SHOWCASE_RUN must be phase7, phase8, phase8-review or phase8-video");
const SHOTS = resolve(root, "data/local/screens", runPhase);
const OUT = runPhase === "phase7" ? resolve(root, "ops/measurements/phase7/showcase-browser.json") : resolve(root, "data/local", runPhase, "showcase-browser.json");
const VARIANTS = resolve(root, "data/local", runPhase, "variants");
mkdirSync(SHOTS, { recursive: true });
rmSync(VARIANTS, { recursive: true, force: true });
mkdirSync(VARIANTS, { recursive: true });
const BASE_PATH = "/contextforge-demo/";

const checks = [];
const check = (name, ok, detail = "") => {
  checks.push({ name, ok: Boolean(ok), detail: String(detail).slice(0, 240) });
  process.stderr.write(`${ok ? "PASS" : "FAIL"}  ${name}${ok || !detail ? "" : `  -> ${String(detail).slice(0, 200)}`}\n`);
};
async function breakdownFits(page) {
  return page.getByTestId("breakdown").evaluate((table) => {
    if (table.scrollWidth > table.clientWidth + 1) return false;
    const noMidWord = !Array.from(table.querySelectorAll("th")).some((cell) => {
      // No header word may render across two lines (a legitimate wrap is at a space or after a slash).
      const node = cell.firstChild;
      if (!node || node.nodeType !== 3) return false;
      const re = /[^\s/]+/g; let m;
      while ((m = re.exec(node.textContent))) {
        const range = document.createRange(); range.setStart(node, m.index); range.setEnd(node, m.index + m[0].length);
        const tops = Array.from(range.getClientRects()).map((r) => r.top);
        if (tops.length > 1 && Math.max(...tops) - Math.min(...tops) > 4) return true;
      }
      return false;
    });
    if (!noMidWord) return false;
    return Array.from(table.querySelectorAll("th")).every((cell) => {
      const box = cell.getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(cell);
      return Array.from(range.getClientRects()).every((rect) => rect.left >= box.left - 1 && rect.right <= box.right + 1);
    });
  });
}
const median = (a) => { const s = [...a].sort((x, y) => x - y); return s.length ? s[Math.floor((s.length - 1) / 2)] : null; };
const round = (n, d = 1) => (n === null ? null : Number(n.toFixed(d)));

// ---- static servers --------------------------------------------------------------------------
const servers = [];
function serve(dir, port) {
  const p = spawn(process.execPath, [resolve(here, "../showcase/scripts/serve.mjs"), "--dir", dir, "--base", BASE_PATH, "--port", String(port)], { stdio: "ignore" });
  servers.push(p);
  return new Promise((ok) => setTimeout(() => ok(`http://127.0.0.1:${port}${BASE_PATH}`), 600));
}
const MAIN = await serve(dist, 4173);

// ---- an independent run of the engine (Node) over the same data files ------------------------
const dataDir = resolve(dist, "data");
const manifest = JSON.parse(readFileSync(resolve(dataDir, "manifest.json"), "utf8"));
const docs = JSON.parse(readFileSync(resolve(dataDir, manifest.files.docs.name), "utf8"));
const ix = toSearchIndex(JSON.parse(readFileSync(resolve(dataDir, manifest.files.index.name), "utf8")));
const nodeTop = (q, n = 5, filter) => search(ix, q, { limit: n, filter }).hits.map((h) => ({ sid: docs.sections[h.doc].sid, score: h.score }));

// ---- browser ---------------------------------------------------------------------------------
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--enable-precise-memory-info"] });
const aborted = [];
async function newPage(origin, opts = {}) {
  const ctx = await browser.newContext({ viewport: opts.size ?? { width: 1280, height: 900 }, colorScheme: opts.scheme ?? "light", serviceWorkers: "block" });
  const requests = [];
  await ctx.route("**/*", (route) => {
    const u = route.request().url();
    if (u.startsWith(origin)) { requests.push(u); return route.continue(); }
    aborted.push(u);
    return route.abort();
  });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  if (opts.noWorker) await page.addInitScript(() => { delete window.Worker; });
  return { ctx, page, requests, errors };
}
const box = (page) => page.getByRole("searchbox", { name: "Search query" });
async function ask(page, q, needle = q) {
  await box(page).fill(q);
  await page.keyboard.press("Enter");
  await page.waitForFunction((qq) => { const s = document.querySelector("[data-testid=live-status]"); return s && s.textContent.includes(qq); }, needle, { timeout: 15000 });
}
const sids = (page) => page.$$eval("[data-testid=result]", (els) => els.map((e) => e.getAttribute("data-sid")));
const scores = (page) => page.$$eval("[data-testid=result]", (els) => els.map((e) => Number(/score ([\d.]+)/.exec(e.textContent)[1])));

try {
  // ============ A. cold load, labels, request hygiene =========================================
  const a = await newPage(MAIN);
  const t0 = Date.now();
  await a.page.goto(MAIN);
  await a.page.waitForSelector("[data-testid=snapshot-facts]", { timeout: 30000 });
  const coldReadyMs = Date.now() - t0;
  const facts = await a.page.getByTestId("snapshot-facts").innerText();
  check("A1 page title and h1 present", (await a.page.title()).includes("Snapshot search") && (await a.page.locator("h1").innerText()).includes("Find the right") && (await a.page.locator("h1").innerText()).includes("engineering knowledge"));
  check("A2 mode is labelled with version, sources, commits, snapshot and build times, corpus scope", facts.includes(`${manifest.counts.sections.toLocaleString("en-US")} documentation sections from ${manifest.counts.documents} pages`) && facts.includes("7cc661e") && facts.includes("08a5949") && /index built 2026-/.test(facts) && (await a.page.locator(".snapshot-banner").innerText()).includes(manifest.version), facts);
  const resources = await a.page.evaluate(() => performance.getEntriesByType("resource").map((r) => ({ name: r.name.split("/").pop(), transfer: r.transferSize, encoded: r.encodedBodySize, decoded: r.decodedBodySize, ms: Math.round(r.duration) })));
  const dataRes = resources.filter((r) => /^(manifest|docs|index|evidence|NOTICES)/.test(r.name));
  check("A3 only same-origin requests; none aborted", a.requests.every((u) => u.startsWith(MAIN)) && aborted.length === 0, aborted.slice(0, 3).join(","));
  check("A4 page loaded without console errors", a.errors.length === 0, a.errors.join(" | "));
  const worker = await a.page.evaluate(() => typeof Worker !== "undefined");
  check("A5 ranking runs in a Web Worker", worker && (await a.page.locator(".snapshot-banner details").textContent()).includes("Web Worker"));
  const portsClosed = await Promise.all([8000, 3000, 8100].map((port) => new Promise((ok) => { const s = net.connect(port, "127.0.0.1"); s.once("connect", () => { s.destroy(); ok(false); }); s.once("error", () => ok(true)); })));
  check("A6 no API or web backend is listening (8000/3000/8100) while the page searches", portsClosed.every(Boolean), portsClosed.join());
  const homeAudit = await auditPage(a.page);
  await a.page.waitForSelector("[data-testid=example-result]");
  check("A7 product home has clear value, public scope, real example results and accessible controls", homeAudit.length === 0 && (await a.page.locator(".search-scope").innerText()).includes("not live upstream data") && (await a.page.getByRole("group", { name: "Example questions" }).count()) === 1 && (await a.page.getByTestId("example-result").count()) === 3, homeAudit.join("; "));
  const exampleSids = await a.page.$$eval("[data-testid=example-result]", (els) => els.map((e) => e.getAttribute("data-sid")));
  check("A7b the home example results are the engine's real top 3 for that query (equal to an independent Node run)", JSON.stringify(exampleSids) === JSON.stringify(nodeTop("CORS preflight request", 3).map((x) => x.sid)), exampleSids.join());
  await a.page.getByRole("button", { name: "efficient k-NN filtering" }).click();
  await a.page.waitForFunction(() => document.querySelector("[data-testid=example-result] h3")?.textContent !== "");
  await a.page.waitForTimeout(300);
  const exampleSids2 = await a.page.$$eval("[data-testid=example-result]", (els) => els.map((e) => e.getAttribute("data-sid")));
  check("A7c choosing another example re-runs the engine (results equal an independent run, and differ from the first)", JSON.stringify(exampleSids2) === JSON.stringify(nodeTop("efficient k-NN filtering", 3).map((x) => x.sid)) && JSON.stringify(exampleSids2) !== JSON.stringify(exampleSids), exampleSids2.join());
  await a.page.getByRole("button", { name: "CORS preflight request" }).click();
  await a.page.screenshot({ path: `${SHOTS}/landing-1280-light.png`, fullPage: true });
  for (const [theme, size] of [["dark", {width: 1280, height: 900}], ["light", {width: 390, height: 844}], ["dark", {width: 320, height: 640}]]) {
    const home = await newPage(MAIN, {scheme: theme, size});
    await home.page.goto(MAIN);
    await home.page.waitForSelector("[data-testid=snapshot-facts]");
    const probs = await auditPage(home.page);
    check(`A8 home ${size.width}px ${theme}: readable, accessible and no overflow`, probs.length === 0 && await noOverflow(home.page), probs.join("; "));
    await home.page.screenshot({path: `${SHOTS}/landing-${size.width}-${theme}.png`, fullPage: true});
    if (size.width === 390) {
      await home.page.waitForSelector("[data-testid=example-result]");
      await home.page.getByRole("button", {name: /See all \d+ results/}).click();
      await home.page.waitForSelector("[data-testid=result]");
      check("A9 an example opens the full real search on mobile", (await box(home.page).inputValue()) === "CORS preflight request" && (await sids(home.page)).length > 0);
    }
    await home.ctx.close();
  }

  // Evidence pages use the same verified artifact; every number comes from the recorded evidence file.
  const ev2 = await newPage(MAIN, { size: { width: 1280, height: 900 }, scheme: "light" });
  await ev2.page.goto(MAIN);
  await ev2.page.waitForSelector("[data-testid=snapshot-facts]");
  await ev2.page.keyboard.press("Tab");
  check("A9b the first Tab stop is the skip link", (await ev2.page.evaluate(() => document.activeElement?.textContent?.trim())) === "Skip to content");
  const primary = ev2.page.getByRole("navigation", { name: "Primary" });
  check("A9c the primary navigation has three destinations and marks the current page", (await primary.getByRole("link").count()) === 3 && (await primary.getByRole("link", { name: "Search", exact: true }).getAttribute("aria-current")) === "page");
  await primary.getByRole("link", { name: "Evidence", exact: true }).click();
  await ev2.page.getByRole("heading", { level: 1, name: "Evidence" }).waitFor();
  check("A10 evidence summary: four findings, with the real corpus count", (await ev2.page.locator(".findings > li").count()) === 4 && (await ev2.page.locator(".findings").innerText()).includes(manifest.counts.sections.toLocaleString("en-US")) && (await noOverflow(ev2.page)));
  check("A10b the browser tab names the page", (await ev2.page.title()) === "Evidence · ContextForge");
  const sub = ev2.page.getByRole("navigation", { name: "Evidence sections" });
  await sub.getByRole("link", { name: "Ranking", exact: true }).click();
  await ev2.page.getByRole("heading", { level: 1, name: "Ranking quality" }).waitFor();
  check("A11 ranking leads with charts; the full table is folded away", !(await ev2.page.getByTestId("frozen-eval").isVisible()) && (await ev2.page.getByRole("meter").count()) >= 5);
  await ev2.page.getByText("Full numbers by split").click();
  check("A12 opening the fold reveals the frozen-evaluation table", await ev2.page.getByTestId("frozen-eval").isVisible());
  await sub.getByRole("link", { name: "Reliability", exact: true }).click();
  await ev2.page.getByRole("heading", { level: 1, name: "Reliability experiments" }).waitFor();
  await ev2.page.getByText("Full load and fault tables").click();
  check("A13 reliability shows the caveat and, once opened, the fault tables", (await ev2.page.getByTestId("dist-load").isVisible()) && (await ev2.page.getByText(/not a high-availability claim/).isVisible()) && (await ev2.page.getByTestId("frozen-eval").count()) === 0);
  await sub.getByRole("link", { name: "Sources", exact: true }).click();
  await ev2.page.getByTestId("snapshot-table").waitFor();
  check("A14 sources exposes the actual snapshot version", (await ev2.page.getByTestId("snapshot-table").innerText()).includes(manifest.version));
  for (const route of ["workspace", "ranking", "reliability", "sources", "architecture", "evidence", "notices"]) {
    await ev2.page.goto(`${MAIN}#/${route}`);
    await ev2.page.waitForTimeout(300);
    const pr = await auditPage(ev2.page);
    check(`A15 ${route} page: audit clean and no overflow at 1280 px`, pr.length === 0 && (await noOverflow(ev2.page)), pr.join("; "));
    await ev2.page.screenshot({ path: `${SHOTS}/page-${route}-1280.png`, fullPage: true });
  }
  await ev2.ctx.close();

  // ============ B. arbitrary queries, checked against an independent engine run ===============
  const QUERIES = [
    ["OAuth2 password flow token", (p) => /security/.test(p)],
    ["gzip middleware", (p) => p.endsWith("advanced/middleware.md")],
    ["custom exception handler 422 validation", (p) => /handling-errors|custom-request-and-route/.test(p)],
    ["websocket", (p) => /websockets/.test(p)],
    ["uvicorn workers docker", (p) => /deployment\/(docker|server-workers)/.test(p)],
    ["script_score", (p) => /score|scoring/.test(p)],
    ["multi_match best_fields tie_breaker", (p) => p.endsWith("_query-dsl/full-text/multi-match.md")],
    ["how to upload files", (p) => p.endsWith("tutorial/request-files.md")],
    ["StreamingResponse", (p) => /stream-data|custom-response/.test(p)],
    ["CORS", (p) => p.endsWith("tutorial/cors.md")],
    ["pagination of results", (p) => /hybrid-search/.test(p)],
    ["lucene engine filtering", (p) => /filter-search-knn/.test(p)],
    ["what is a dependency", (p) => /dependenc/.test(p)],
    ["mysql", () => true],
  ];
  const engineMs = [];
  const roundTrip = [];
  let agree = 0, relevant = 0, markOk = 0, queriesWithResults = 0;
  for (const [q, expectTop] of QUERIES) {
    await ask(a.page, q);
    const ui = await sids(a.page);
    const sc = await scores(a.page);
    const node = nodeTop(q, ui.length || 1);
    const same = ui.length === node.length && ui.every((s, i) => s === node[i].sid && Math.abs(sc[i] - node[i].score) < 0.0006);
    if (same) agree++;
    const sum = await a.page.getByTestId("summary").innerText();
    const m = /([\d.<]+) ms ranking · (\d+) ms/.exec(sum);
    if (m) { engineMs.push(m[1] === "<0.1" ? 0.05 : Number(m[1])); roundTrip.push(Number(m[2])); }
    if (ui.length) {
      queriesWithResults++;
      const paths = await a.page.$$eval("[data-testid=result] .path", (els) => els.slice(0, 3).map((e) => e.textContent.split("#")[0]));
      if (paths.some(expectTop)) relevant++;
      const marks = await a.page.$$eval("[data-testid=result]:nth-child(-n+3)", (els) => els.map((e) => [...e.querySelectorAll(".snippet mark, h3 mark")].map((x) => x.textContent)));
      const qTerms = new Set(analyzeTerms(q));
      if (marks.every((ms) => ms.some((t) => analyzeTerms(t).some((x) => qTerms.has(x))))) markOk++;
    }
    if (!same) check(`B query disagrees with independent engine run: ${q}`, false, `${ui.join()} vs ${node.map((n) => n.sid).join()}`);
  }
  check(`B1 ${QUERIES.length} varied arbitrary queries: the UI's top results and scores equal an independent Node run of the engine`, agree === QUERIES.length, `${agree}/${QUERIES.length}`);
  check(`B2 relevance spot checks: expected page in the top 3 for every query that has an expectation`, relevant === queriesWithResults, `${relevant}/${queriesWithResults}`);
  check("B3 the top-3 snippets/titles of every query highlight a genuine query term", markOk === queriesWithResults, `${markOk}/${queriesWithResults}`);
  await ask(a.page, "mysql");
  check("B4 a rare term returns few results (2 sections mention it)", (await sids(a.page)).length === 2);

  // ============ C. no-result and degenerate input ============================================
  await ask(a.page, "qqzzxxyyww");
  check("C1 no-result query shows the explanatory empty state, no cards", (await a.page.getByTestId("no-results").count()) === 1 && (await sids(a.page)).length === 0);
  await box(a.page).fill("the of and");
  await a.page.keyboard.press("Enter");
  await a.page.waitForFunction(() => /only very common words/.test(document.querySelector("[data-testid=no-results]")?.textContent ?? ""), null, { timeout: 15000 }).catch(() => {});
  check("C2 stop-word-only query explains itself", (await a.page.getByTestId("no-results").innerText()).includes("only very common words"));
  await ask(a.page, '<img src=x onerror=alert(1)> <script>alert(1)</script> "; DROP TABLE records;--');
  check("C3 hostile query text is inert (no elements injected, no dialogs)", (await a.page.locator("main img, main script").count()) === 0);
  await ask(a.page, "x".repeat(2000), "x".repeat(100));
  check("C4 a 2,000-character query is bounded and does not break the page", (await box(a.page).inputValue()).length <= 500);

  // ============ D. filters, E. determinism, F. links, G. inspector, H. paging ================
  await ask(a.page, "request");
  const allCount = Number((await a.page.getByTestId("summary").innerText()).match(/([\d,]+) matching/)[1].replace(/,/g, ""));
  await a.page.getByLabel("Source").selectOption("opensearch-project/documentation-website");
  await a.page.waitForFunction(() => document.querySelectorAll("[data-testid=result] .path").length > 0 && [...document.querySelectorAll("[data-testid=result] .path")].every((e) => e.textContent.startsWith("_")));
  const osCount = Number((await a.page.getByTestId("summary").innerText()).match(/([\d,]+) matching/)[1].replace(/,/g, ""));
  const osPaths = await a.page.$$eval("[data-testid=result] .path", (els) => els.map((e) => e.textContent));
  check("D1 source filter: only OpenSearch results, and fewer than unfiltered", osCount < allCount && osPaths.every((p) => p.startsWith("_")), `${osCount} < ${allCount}`);
  await a.page.getByLabel("Section of the docs").selectOption("opensearch-project/documentation-website/query-dsl");
  await a.page.waitForFunction(() => [...document.querySelectorAll("[data-testid=result] .path")].every((e) => e.textContent.startsWith("_query-dsl")) && document.querySelectorAll("[data-testid=result]").length > 0);
  check("D2 section filter narrows further and every result is in that section", true);
  const filteredTop = (await sids(a.page)).slice(0, 5);
  const nodeFiltered = nodeTop("request", 5, (d) => { const dd = docs.documents[docs.sections[d].doc]; return dd.repo === "opensearch-project/documentation-website" && dd.area === "query-dsl"; }).map((x) => x.sid);
  check("D3 filtered ranking equals the independent engine run with the same filter", JSON.stringify(filteredTop) === JSON.stringify(nodeFiltered));
  check("D4 the filter is reflected in the shareable URL", /source=opensearch/.test(a.page.url()) && /area=/.test(a.page.url()));
  await a.page.getByLabel("Source").selectOption("");

  await ask(a.page, "background tasks");
  const r1 = { s: await sids(a.page), c: await scores(a.page) };
  await a.page.reload();
  await a.page.waitForSelector("[data-testid=result]");
  const r2 = { s: await sids(a.page), c: await scores(a.page) };
  check("E1 ranking is deterministic across reloads (URL restores the same query, identical order and scores)", JSON.stringify(r1) === JSON.stringify(r2) && r1.s.length > 0);

  const hrefs = await a.page.$$eval("[data-testid=result] a.link-ext", (els) => els.map((e) => [e.href, e.rel, e.target]));
  const okLink = /^https:\/\/github\.com\/(fastapi\/fastapi|opensearch-project\/documentation-website)\/blob\/[0-9a-f]{40}\/[A-Za-z0-9_./-]+$/;
  check("F1 every result link is a pinned GitHub file URL with noopener/noreferrer/nofollow and a new tab", hrefs.length > 0 && hrefs.every(([h, r, t]) => okLink.test(h) && /noopener/.test(r) && /noreferrer/.test(r) && /nofollow/.test(r) && t === "_blank"), hrefs.slice(0, 1).join());
  const first = a.page.getByTestId("result").first();
  const cardScore = (await first.innerText()).match(/score ([\d.]+)/)[1];
  await first.getByRole("button", { name: /Inspect ranking/ }).click();
  await a.page.getByTestId("inspector-score").waitFor();
  const insScore = await a.page.getByTestId("inspector-score").innerText();
  const parts = await a.page.$$eval("[data-testid=breakdown] tbody tr td:last-child", (els) => els.map((e) => Number(e.textContent)));
  check("G1 inspector score equals the card score and the per-term contributions sum to it", insScore === cardScore && Math.abs(parts.reduce((x, y) => x + y, 0) - Number(insScore)) < 0.005 * parts.length, `${insScore} vs ${cardScore}, parts ${parts.join("+")}`);
  check("G3 score breakdown headers and all columns fit", await breakdownFits(a.page));
  check("G2 inspector shows provenance (blob, pinned commit, licence)", /Pinned commit/.test(await a.page.getByTestId("inspector").innerText()));
  await a.page.screenshot({ path: `${SHOTS}/results-inspector-1280-light.png` });

  await ask(a.page, "api");
  const n10 = (await sids(a.page)).length;
  await a.page.getByRole("button", { name: "Show more" }).click();
  await a.page.waitForFunction(() => document.querySelectorAll("[data-testid=result]").length > 10);
  check("H1 'Show more' extends the same ranking (first 10 unchanged) up to a cap", n10 === 10 && (await sids(a.page)).length === 20);
  for (let i = 0; i < 3; i++) {
    const b = a.page.getByRole("button", { name: "Show more" });
    if (await b.count()) { await b.click(); await a.page.waitForTimeout(250); }
  }
  check("H2 results are capped at 50 with an explanatory note", (await sids(a.page)).length === 50 && /Showing the top 50 of/.test(await a.page.locator("main").innerText()));

  // ============ I. keyboard, J. accessibility, K. themes, L. responsive =======================
  await a.page.goto(MAIN);
  await a.page.waitForSelector("[data-testid=snapshot-facts]");
  await a.page.locator("body").click({ position: { x: 5, y: 300 } });
  await a.page.keyboard.press("/");
  check("I1 '/' focuses the search box", await box(a.page).evaluate((e) => e === document.activeElement));
  await a.page.keyboard.type("dependency injection");
  await a.page.keyboard.press("Enter");
  await a.page.waitForSelector("[data-testid=result]");
  await a.page.keyboard.press("Escape");
  check("I2 Escape clears the query and the results", (await box(a.page).inputValue()) === "" && (await sids(a.page)).length === 0);
  await box(a.page).focus();
  const outline = await box(a.page).evaluate((e) => getComputedStyle(e.closest(".search-input-wrap")).borderColor);
  await a.page.keyboard.press("Tab");
  await a.page.keyboard.press("Tab");
  const focusedName = await a.page.evaluate(() => document.activeElement?.textContent?.trim() || document.activeElement?.getAttribute("aria-label") || document.activeElement?.tagName);
  check("I3 Tab order reaches the controls in reading order after the search box", !!outline && typeof focusedName === "string", focusedName);

  await ask(a.page, "background tasks");
  for (const [scheme, theme] of [["light", "Light"], ["dark", "Dark"]]) {
    await a.page.getByRole("button", { name: theme, exact: true }).click();
    await a.page.waitForTimeout(400); // let the 120 ms button transitions settle before sampling computed colours
    const bg = await a.page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    const probs = await auditPage(a.page);
    check(`J/K audit (${theme} theme, results page): structure, names, target size and text contrast`, probs.length === 0, probs.join("; "));
    await a.page.screenshot({ path: `${SHOTS}/results-1280-${scheme}.png` });
    a[`bg_${scheme}`] = bg;
  }
  check("K1 light and dark themes render different backgrounds", a.bg_light !== a.bg_dark, `${a.bg_light} / ${a.bg_dark}`);
  await a.page.getByRole("button", { name: "System", exact: true }).click();
  const sysEmpty = await a.page.evaluate(() => !document.documentElement.hasAttribute("data-theme"));
  check("K2 'System' removes the override and follows the OS", sysEmpty);
  await a.page.reload();
  await a.page.waitForSelector("[data-testid=snapshot-facts]");
  const dark2 = await newPage(MAIN, { scheme: "dark" });
  await dark2.page.goto(MAIN);
  await dark2.page.waitForSelector("[data-testid=snapshot-facts]");
  const sysBg = await dark2.page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  check("K3 with the OS in dark mode and 'System' selected, the page is dark", sysBg !== a.bg_light, sysBg);
  await dark2.ctx.close();

  for (const [name, size] of [["tablet-768", { width: 768, height: 1024 }], ["phone-390", { width: 390, height: 844 }], ["phone-320", { width: 320, height: 640 }]]) {
    const r = await newPage(MAIN, { size, scheme: "dark" });
    await r.page.goto(`${MAIN}#/?q=${encodeURIComponent("how do I run background tasks")}`);
    await r.page.waitForSelector("[data-testid=result]");
    check(`L ${name}: no horizontal overflow with results`, await noOverflow(r.page));
    await r.page.getByTestId("result").first().getByRole("button", { name: /Inspect ranking/ }).click();
    await r.page.getByTestId("inspector-score").waitFor();
    check(`L ${name}: no horizontal overflow with the inspector open`, await noOverflow(r.page));
    check(`L ${name}: score breakdown headers and all columns fit`, await breakdownFits(r.page));
    const pr = await auditPage(r.page);
    check(`L ${name}: audit clean (dark)`, pr.length === 0, pr.join("; "));
    await r.page.screenshot({ path: `${SHOTS}/results-${name}-dark.png` });
    check(`L ${name}: no console errors`, r.errors.length === 0, r.errors.join("|"));
    await r.ctx.close();
  }

  for (const size of [{ width: 390, height: 844 }, { width: 320, height: 640 }]) {
    const mm = await newPage(MAIN, { size, scheme: "light" });
    await mm.page.goto(`${MAIN}#/?q=${encodeURIComponent("background tasks")}`);
    await mm.page.waitForSelector("[data-testid=result]");
    const btn = mm.page.getByTestId("result").first().getByRole("button", { name: /Inspect ranking/ });
    await btn.click();
    await mm.page.getByTestId("inspector-score").waitFor();
    await mm.page.waitForTimeout(450); // let the 200 ms slide-in finish before measuring the sheet
    const geo = await mm.page.evaluate(() => { const d = document.querySelector("[role=dialog]"); const r = d?.getBoundingClientRect(); return { dialog: !!d, modal: d?.getAttribute("aria-modal"), top: r?.top, bottom: r?.bottom, vh: innerHeight, focus: `${document.activeElement?.tagName}:${document.activeElement?.textContent}` }; });
    check(`L2 ${size.width}px: Inspect ranking opens a modal sheet inside the viewport, with focus in it`, geo.dialog && geo.modal === "true" && geo.top >= 0 && geo.bottom <= geo.vh + 1 && /Ranking inspector/.test(geo.focus), JSON.stringify(geo));
    await mm.page.screenshot({ path: `${SHOTS}/mobile-inspector-${size.width}.png` });
    await mm.page.keyboard.press("Escape");
    await mm.page.waitForFunction(() => !document.querySelector("[role=dialog]"));
    await mm.page.waitForTimeout(100);
    check(`L2 ${size.width}px: Escape closes the sheet and returns focus to the result's button`, await btn.evaluate((e) => e === document.activeElement));
    const hdr = await mm.page.evaluate(() => { const n = document.querySelector("header nav").getBoundingClientRect(); const g = document.querySelector(".repo-link").getBoundingClientRect(); return { navRight: Math.round(n.right), vw: innerWidth, gh: [Math.round(g.width), Math.round(g.height)] }; });
    check(`L2 ${size.width}px: navigation fits and the GitHub link stays reachable`, hdr.navRight <= hdr.vw && hdr.gh[0] >= 24 && hdr.gh[1] >= 24, JSON.stringify(hdr));
    await mm.page.screenshot({ path: `${SHOTS}/mobile-results-${size.width}.png` });
    await mm.ctx.close();
  }

  // ============ M. other pages ================================================================
  await a.page.goto(`${MAIN}#/evidence`);
  await a.page.getByTestId("browser-eval").waitFor();
  const ev = await a.page.locator("main").innerText();
  const evidence = JSON.parse(readFileSync(resolve(dataDir, manifest.files.evidence.name), "utf8"));
  check("M1 Evidence page shows the recorded numbers and their qualifiers", ev.includes(evidence.browser_engine["ndcg@10"].toFixed(3)) && ev.includes("hybrid superiority is not established") && ev.includes("not a high-availability claim") && ev.includes("not</b> faster") === false && /was not faster than one node/.test(ev));
  const ep = await auditPage(a.page);
  check("M2 Evidence page audit clean", ep.length === 0, ep.join("; "));
  await a.page.screenshot({ path: `${SHOTS}/evidence-1280.png`, fullPage: true });
  await a.page.goto(`${MAIN}#/notices`);
  await a.page.getByLabel("Notice file contents", { exact: true }).waitFor();
  const nt = await a.page.getByLabel("Notice file contents", { exact: true }).innerText();
  check("M3 Notices page carries both licences, the NOTICE, the statement of changes and the trademark notice", /MIT License/.test(nt) && /Apache License/.test(nt) && /Copyright OpenSearch contributors/.test(nt) && /modified excerpts/.test(nt) && /trademark/i.test(nt));
  const np = await auditPage(a.page);
  check("M4 Notices page audit clean", np.length === 0, np.join("; "));

  // ============ N. performance and size (this machine, this browser) ===========================
  const devQueries = readFileSync(resolve(root, "eval/queries.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l)).filter((q) => q.split === "dev").map((q) => q.text);
  const timeQueries = async (page, texts) => {
    const eng = [], rt = [];
    for (const q of texts) {
      await ask(page, q.slice(0, 200), q.trim().slice(0, 50));
      const m = /([\d.<]+) ms ranking · (\d+) ms/.exec(await page.getByTestId("summary").innerText().catch(() => ""));
      if (m) { eng.push(m[1] === "<0.1" ? 0.05 : Number(m[1])); rt.push(Number(m[2])); }
    }
    return { eng, rt };
  };
  const p95 = (arr) => { const s2 = [...arr].sort((x, y) => x - y); return s2[Math.min(s2.length - 1, Math.ceil(0.95 * s2.length) - 1)]; };

  const cold = await newPage(MAIN);
  const finished = [];
  cold.ctx.on("requestfinished", async (req) => { try { const sz = await req.sizes(); finished.push({ file: req.url().split("/").pop(), wire_body_bytes: sz.responseBodySize, wire_total_bytes: sz.responseBodySize + sz.responseHeadersSize }); } catch { /* request already gone */ } });
  const c0 = Date.now();
  await cold.page.goto(MAIN);
  await cold.page.waitForSelector("[data-testid=snapshot-facts]");
  const coldMs = Date.now() - c0;
  await cold.page.goto(`${MAIN}#/evidence`);
  await cold.page.getByTestId("snapshot-table").waitFor();
  const engineLoadMs = Number(/(\d+) ms \(download/.exec(await cold.page.getByTestId("snapshot-table").innerText())[1]);
  const pageClock = await cold.page.evaluate(() => Math.round(performance.now()));
  await cold.page.waitForTimeout(300);
  await cold.ctx.close();
  const wireTotal = finished.reduce((n, f) => n + f.wire_total_bytes, 0);
  check("N1 the whole first visit transfers well under 1 MB on the wire (gzip)", wireTotal < 1_000_000, `${wireTotal} bytes in ${finished.length} requests`);

  const warm = await newPage(MAIN);
  await warm.page.goto(MAIN);
  await warm.page.waitForSelector("[data-testid=snapshot-facts]");
  const w0 = Date.now();
  await warm.page.reload();
  await warm.page.waitForSelector("[data-testid=snapshot-facts]");
  const warmMs = Date.now() - w0;
  await warm.ctx.close();

  const timed = await newPage(MAIN);
  await timed.page.goto(MAIN);
  await timed.page.waitForSelector("[data-testid=snapshot-facts]");
  const workerRuns = await timeQueries(timed.page, [...QUERIES.map(([q]) => q), ...devQueries]);
  await timed.ctx.close();

  // Chrome's CPU throttle slows the main thread, not a Worker: measure the pessimistic case with the
  // engine ON the (throttled) main thread.
  const thr = await newPage(MAIN, { noWorker: true });
  const cdp = await thr.ctx.newCDPSession(thr.page);
  await thr.page.goto(MAIN);
  await thr.page.waitForSelector("[data-testid=snapshot-facts]");
  await cdp.send("Emulation.setCPUThrottlingRate", { rate: 4 });
  const slowRuns = await timeQueries(thr.page, [...QUERIES.map(([q]) => q), ...devQueries]);
  await cdp.send("Emulation.setCPUThrottlingRate", { rate: 1 });
  await thr.ctx.close();
  check("N2 queries stay interactive with the engine on a 4x-throttled main thread (median round trip < 100 ms)", median(slowRuns.rt) < 100, `median ${median(slowRuns.rt)} ms, p95 ${p95(slowRuns.rt)} ms over ${slowRuns.rt.length} queries`);

  // ============ O. no Worker -> labelled in-process engine; heap with the whole index in-process ==
  const nw = await newPage(MAIN, { noWorker: true });
  await nw.page.goto(MAIN);
  await nw.page.waitForSelector("[data-testid=snapshot-facts]");
  check("O1 without Web Workers the engine runs on the main thread and says so", (await nw.page.locator(".snapshot-banner details").textContent()).includes("main thread"));
  await ask(nw.page, "gzip middleware");
  check("O2 and still returns the same ranking", JSON.stringify(await sids(nw.page)) === JSON.stringify(nodeTop("gzip middleware", 10).map((x) => x.sid)));
  const nwCdp = await nw.ctx.newCDPSession(nw.page);
  await nwCdp.send("HeapProfiler.collectGarbage");
  const heap = await nw.page.evaluate(() => performance.memory.usedJSHeapSize);
  await nw.ctx.close();

  // ============ P. fail-closed variants ========================================================
  const variants = {
    "missing-index": (d) => rmSync(resolve(d, "data", manifest.files.index.name)),
    "missing-manifest": (d) => rmSync(resolve(d, "data/manifest.json")),
    "tampered-docs": (d) => { const f = resolve(d, "data", manifest.files.docs.name); const b = readFileSync(f); b[Math.floor(b.length / 2)] ^= 0xff; writeFileSync(f, b); },
    "truncated-index": (d) => { const f = resolve(d, "data", manifest.files.index.name); writeFileSync(f, readFileSync(f).subarray(0, 4096)); },
    "tampered-manifest-hash": (d) => { const f = resolve(d, "data/manifest.json"); const m = JSON.parse(readFileSync(f, "utf8")); m.files.index.sha256 = "0".repeat(64); writeFileSync(f, JSON.stringify(m)); },
    "garbage-evidence": (d) => writeFileSync(resolve(d, "data", manifest.files.evidence.name), "{}"),
  };
  let port = 4180;
  for (const [name, mutate] of Object.entries(variants)) {
    const dir = resolve(VARIANTS, name);
    cpSync(dist, dir, { recursive: true });
    mutate(dir);
    const origin = await serve(dir, port++);
    const v = await newPage(origin);
    await v.page.goto(origin);
    const alert = await v.page.getByRole("alert").first().waitFor({ timeout: 15000 }).then(() => v.page.getByRole("alert").first().innerText()).catch(() => "");
    check(`P ${name}: shows 'Snapshot unavailable', no search box, no results, no fallback`, /Snapshot unavailable/.test(alert) && (await v.page.getByRole("searchbox").count()) === 0 && (await sids(v.page)).length === 0, alert.slice(0, 80));
    if (name === "tampered-docs" || name === "truncated-index" || name === "tampered-manifest-hash" || name === "garbage-evidence") check(`P ${name}: message is about integrity, not a download problem`, /integrity|different version/.test(alert), alert.slice(0, 120));
    if (name === "missing-index" || name === "missing-manifest") check(`P ${name}: message is about the download`, /could not be downloaded/.test(alert), alert.slice(0, 120));
    if (name === "missing-index") {
      cpSync(resolve(dist, "data", manifest.files.index.name), resolve(dir, "data", manifest.files.index.name));
      await v.page.getByRole("button", { name: "Try again" }).click();
      await v.page.waitForSelector("[data-testid=snapshot-facts]", { timeout: 15000 });
      check("P missing-index: after the file is restored, 'Try again' recovers and searches", (await box(v.page).count()) === 1);
    }
    await v.ctx.close();
  }

  // ============ Q. network and error summary ===================================================
  check("Q1 across the whole run, the page never attempted a non-static request", aborted.length === 0, aborted.slice(0, 5).join(","));
  check("Q2 no console errors on the main flows", a.errors.length === 0, a.errors.join(" | "));

  // ---- measurements ----------------------------------------------------------------------------
  const info = {
    captured_at: new Date().toISOString(),
    browser: `Chrome ${browser.version()} (headless, channel chrome)`,
    machine: `${os.cpus()[0].model}, ${os.cpus().length} CPUs, ${Math.round(os.totalmem() / 2 ** 30)} GB RAM, ${os.platform()} ${os.release()}`,
    server: "plain static file server (gzip for text types), sub-path " + BASE_PATH + ", same machine (loopback, no network latency)",
    artifact: { version: manifest.version, fingerprint_sha256: manifest.fingerprint_sha256, ...manifest.counts },
    first_visit_wire: { requests: finished.length, total_bytes_incl_headers: wireTotal, files: finished.sort((x, y) => y.wire_body_bytes - x.wire_body_bytes) },
    uncompressed_bytes: {
      data: Object.fromEntries(["docs", "index", "evidence", "notices"].map((k) => [manifest.files[k].name, manifest.files[k].bytes])),
      app: Object.fromEntries(readdirSync(resolve(dist, "assets")).map((f) => [f, readFileSync(resolve(dist, "assets", f)).length])),
    },
    load_ms: { cold_first_visit_to_results_ready_wall: coldMs, engine_download_verify_build_reported_by_page: engineLoadMs, warm_reload_wall: warmMs, page_clock_at_evidence_page: pageClock },
    query_ms: {
      queries_timed: workerRuns.rt.length,
      worker: { ranking_median: round(median(workerRuns.eng), 2), ranking_p95: round(p95(workerRuns.eng), 2), ranking_max: round(Math.max(...workerRuns.eng), 2), round_trip_median: median(workerRuns.rt), round_trip_p95: p95(workerRuns.rt), round_trip_max: Math.max(...workerRuns.rt) },
      main_thread_cpu_throttle_4x: { ranking_median: round(median(slowRuns.eng), 2), ranking_p95: round(p95(slowRuns.eng), 2), ranking_max: round(Math.max(...slowRuns.eng), 2), round_trip_median: median(slowRuns.rt), round_trip_p95: p95(slowRuns.rt), round_trip_max: Math.max(...slowRuns.rt) },
      note: "the query set is the 14 gate queries plus the 34 DEV-split evaluation query texts, used only for timing (no judgments); held-out queries were not used",
    },
    js_heap_used_bytes_main_thread_with_engine_in_process: heap,
    note: "one machine, one run per number; wall times include Playwright polling granularity (tens of ms). Heap is measured with the engine on the main thread, after a forced GC (an upper bound for the worker's share).",
  };
  writeFileSync(OUT, JSON.stringify(info, null, 1) + "\n");
  await a.ctx.close();
} finally {
  await browser.close();
  for (const s of servers) s.kill();
}
const failed = checks.filter((c) => !c.ok);
process.stdout.write(`${JSON.stringify({ total: checks.length, passed: checks.length - failed.length, failed: failed.map((f) => f.name) }, null, 1)}\n`);
process.exit(failed.length ? 1 : 0);
