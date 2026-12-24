// Live browser smoke test for the ContextForge web UI against the REAL running stack.
// Needs: scripts/web-up.sh --sandbox (API :8000, web :3000), a local Chrome, the synthetic
// sandbox seeded and projected. It drives the real UI with real queries (no mocks, no fixtures),
// issues short-lived demo tokens through the operator CLI into 0600 files, never prints a token,
// and revokes the sessions and deletes the token files at the end. Screenshots are written to the
// git-ignored data/local/screens/ because they contain real documentation excerpts.
import { spawn, spawnSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, readFileSync, rmSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "../..");
const BASE = process.env.CF_WEB ?? "http://127.0.0.1:3000";
const CLI = resolve(root, ".venv/bin/contextforge");
const SHOTS = resolve(root, "data/local/screens");
const TOKDIR = resolve(root, "data/local/tokens");
mkdirSync(SHOTS, { recursive: true });
mkdirSync(TOKDIR, { recursive: true });

const checks = [];
const check = (name, ok, detail = "") => {
  checks.push({ name, ok: Boolean(ok), detail: String(detail).slice(0, 200) });
  process.stderr.write(`${ok ? "PASS" : "FAIL"}  ${name}${ok || !detail ? "" : `  -> ${String(detail).slice(0, 160)}`}\n`);
};
const cli = (...args) => spawnSync(CLI, args, { cwd: root, encoding: "utf8" });

async function newPage(browser, size = { width: 1280, height: 900 }) {
  const ctx = await browser.newContext({ viewport: size });
  const page = await ctx.newPage();
  const requests = [];
  page.on("request", (r) => requests.push(r.url()));
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  // A 401 is the EXPECTED outcome of the revoked-session step; every other console error counts.
  page.on("console", (m) => m.type() === "error" && !/status of 401/.test(m.text()) && errors.push(m.text()));
  return { ctx, page, requests, errors };
}

async function runSearch(page, q, mode) {
  await page.goto(BASE);
  await page.getByRole("searchbox", { name: "Search query" }).fill(q);
  await page.getByRole("radiogroup", { name: "Retrieval mode" }).getByText(mode, { exact: true }).click();
  await page.keyboard.press("Enter");
  await page.waitForSelector('[data-testid="result"], .empty, .banner.danger', { timeout: 30000 });
}
// Worst WCAG contrast ratio among enabled buttons and links on the current page (computed styles).
const worstButtonContrast = (page) =>
  page.evaluate(() => {
    const parse = (c) => c.match(/[\d.]+/g).map(Number);
    const lin = (v) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    const lum = ([r, g, b]) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
    const bgOf = (el) => { for (let e = el; e; e = e.parentElement) { const c = parse(getComputedStyle(e).backgroundColor); if (c.length < 4 || c[3] > 0.9) return c.slice(0, 3); } return [255, 255, 255]; };
    let worst = 99, who = "";
    for (const el of document.querySelectorAll("button:not([disabled]), a[href]")) {
      if (!el.offsetParent || !el.textContent.trim()) continue;
      const fg = parse(getComputedStyle(el).color).slice(0, 3), bg = bgOf(el);
      const [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x);
      const r = (a + 0.05) / (b + 0.05);
      if (r < worst) { worst = r; who = el.textContent.trim().slice(0, 30); }
    }
    return { worst: Math.round(worst * 100) / 100, who };
  });

// DOM-level accessibility and layout audit of the current page (computed styles, no extra dependency).
// Not a replacement for an assistive-technology review: it checks structure, names, target size,
// inline emphasis and the contrast of EVERY visible text run.
const auditPage = (page) =>
  page.evaluate(() => {
    const problems = [];
    const parse = (c) => (c.match(/[\d.]+/g) ?? []).map(Number);
    const lin = (v) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    const lum = ([r, g, b]) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
    const bgOf = (el) => {
      for (let e = el; e; e = e.parentElement) {
        const st = getComputedStyle(e);
        if (st.backgroundImage !== "none") return null; // gradients/images: not computable here
        const c = parse(st.backgroundColor);
        if (c.length >= 4 && c[3] > 0.9) return c.slice(0, 3);
        if (c.length === 3) return c;
      }
      return [255, 255, 255];
    };
    const visible = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width > 0 && r.height > 0 && st.visibility !== "hidden" && st.display !== "none" && +st.opacity > 0; };
    const name = (el) => (el.getAttribute("aria-label") ?? el.textContent ?? "").trim();
    if (!document.documentElement.lang) problems.push("html has no lang");
    const h1 = document.querySelectorAll("h1");
    if (h1.length !== 1) problems.push(`expected one h1, found ${h1.length}`);
    let prev = 0;
    for (const h of document.querySelectorAll("h1,h2,h3,h4")) { const l = +h.tagName[1]; if (prev && l > prev + 1) problems.push(`heading level jumps h${prev} -> h${l}`); prev = l; }
    for (const [sel, what] of [["header", "banner"], ["nav", "navigation"], ["main", "main"], ["footer", "contentinfo"]]) if (!document.querySelector(sel)) problems.push(`missing ${what} landmark`);
    const ids = [...document.querySelectorAll("[id]")].map((e) => e.id);
    const dup = ids.filter((x, i) => ids.indexOf(x) !== i);
    if (dup.length) problems.push(`duplicate ids: ${[...new Set(dup)].join(",")}`);
    for (const el of document.querySelectorAll("input,select,textarea")) {
      if (el.type === "hidden") continue;
      const named = (el.labels && el.labels.length) || el.getAttribute("aria-label") || el.getAttribute("aria-labelledby");
      if (!named) problems.push(`unnamed form control <${el.tagName.toLowerCase()} ${el.type}>`);
    }
    for (const el of document.querySelectorAll("button,a[href],[role=tab]")) {
      if (!visible(el)) continue;
      if (!name(el)) problems.push(`unnamed ${el.tagName.toLowerCase()}`);
      const r = el.getBoundingClientRect();
      const inline = getComputedStyle(el).display === "inline" && el.tagName === "A"; // inline text links are exempt
      if (!inline && (r.width < 24 || r.height < 24)) problems.push(`target smaller than 24px: "${name(el).slice(0, 24)}" ${Math.round(r.width)}x${Math.round(r.height)}`);
    }
    for (const t of document.querySelectorAll("[role=tab]")) if (!t.hasAttribute("aria-selected")) problems.push("tab without aria-selected");
    for (const el of document.querySelectorAll("p b, p strong, p em, p code, li b, li code, td code")) if (visible(el) && getComputedStyle(el).display === "block") problems.push(`inline emphasis renders as block: "${el.textContent.slice(0, 30)}"`);
    let worst = 99, worstText = "";
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const t = n.nodeValue.trim();
      const el = n.parentElement;
      if (!t || !el || !visible(el) || el.closest("script,style,noscript,pre")) continue;
      const st = getComputedStyle(el);
      const bg = bgOf(el);
      if (!bg) continue;
      const fg = parse(st.color);
      const a = fg.length === 4 ? fg[3] : 1;
      const f = fg.slice(0, 3).map((c, i) => c * a + bg[i] * (1 - a));
      const [x, y] = [lum(f), lum(bg)].sort((p, q) => q - p);
      const ratio = (x + 0.05) / (y + 0.05);
      const large = parseFloat(st.fontSize) >= 24 || (parseFloat(st.fontSize) >= 18.66 && +st.fontWeight >= 700);
      const need = large ? 3 : 4.5;
      if (ratio < need && ratio < worst) { worst = ratio; worstText = t.slice(0, 40); }
    }
    if (worst < 99) problems.push(`text contrast ${worst.toFixed(2)}:1 for "${worstText}"`);
    return problems;
  });
const noOverflow = (page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);

const browser = await chromium.launch({ channel: "chrome", headless: true });
let altServer;
try {
  // ------------------------------------------------------------------ public search, 3 modes x 2 queries
  const { page, requests, errors } = await newPage(browser);
  await page.goto(BASE);
  await page.getByText(/documentation sections from/).waitFor({ timeout: 15000 });
  check("landing shows the real corpus strip from /sources", true, await page.locator(".corpus").innerText());
  const shots = { landing: `${SHOTS}/landing-desktop.png` };
  await page.screenshot({ path: shots.landing, fullPage: true });
  const queries = { Keyword: ["dependency injection", "response_model"], Semantic: ["how to validate request bodies", "nearest neighbour search with a filter"], Hybrid: ["dependency injection", "k-NN vector search filter"] };
  for (const [mode, qs] of Object.entries(queries)) {
    for (const q of qs) {
      await runSearch(page, q, mode);
      const n = await page.getByTestId("result").count();
      const titles = await page.locator('[data-testid="result"] h3').allInnerTexts();
      check(`public ${mode}: "${q}" returns verified results`, n > 0 && titles.every((t) => t.trim()), `${n} results`);
      const hrefs = await page.locator('[data-testid="result"] a[href]').evaluateAll((as) => as.map((a) => a.href));
      check(`public ${mode}: every link is https://github.com`, hrefs.every((h) => h.startsWith("https://github.com/")), hrefs.find((h) => !h.startsWith("https://github.com/")));
      const served = await page.locator(".summary .badge.ok").innerText();
      check(`public ${mode}: summary names the mode served`, served.toLowerCase().includes(mode === "Keyword" ? "bm25" : mode === "Semantic" ? "vector" : "hybrid"), served);
    }
  }
  await page.screenshot({ path: `${SHOTS}/results-desktop.png`, fullPage: true });

  // filters, granularity, inspector, pagination
  await runSearch(page, "dependency injection", "Hybrid");
  await page.getByLabel("Source type").selectOption("doc_section");
  await page.getByLabel("Repository").selectOption("fastapi/fastapi");
  await page.getByRole("radiogroup", { name: "Granularity" }).getByText("Documents", { exact: true }).click();
  await page.getByRole("searchbox", { name: "Search query" }).press("Enter");
  await page.waitForSelector('[data-testid="result"]');
  const badges = await page.locator('[data-testid="result"] .badge').allInnerTexts();
  check("filters: only fastapi/fastapi documentation results", badges.includes("fastapi/fastapi") && !badges.some((b) => b === "opensearch-project/documentation-website" || b.startsWith("Issue")), badges.join("|"));
  await page.getByRole("button", { name: /inspect ranking/i }).first().click();
  const panel = page.getByRole("complementary", { name: "Ranking inspector" });
  await panel.waitFor();
  const ptxt = await panel.innerText();
  check("inspector: shows RRF k and per-arm terms", /k = 60/.test(ptxt) && /Keyword \(BM25\)/.test(ptxt) && /Semantic \(vector\)/.test(ptxt), ptxt.slice(0, 120));
  check("inspector: verification time with honest semantics", /Verified\s+\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC/.test(ptxt) && /REPEATABLE READ/.test(ptxt));
  await page.screenshot({ path: `${SHOTS}/inspector-desktop.png`, fullPage: true });
  await page.getByRole("button", { name: /next/i }).click();
  await page.getByText(/Page 2/).waitFor();
  check("pagination: page 2 starts at rank 11", (await page.locator('[data-testid="result"] .rank').first().innerText()).includes("#11"));

  await runSearch(page, "zzzzqqqxxxyy", "Keyword");
  check("real no-result state is honest", (await page.locator(".empty").innerText()).includes("does not prove the topic is absent"));
  await runSearch(page, "dependency injection", "Keyword");
  check("no network request ever left the origin", requests.every((u) => u.startsWith(BASE)), requests.find((u) => !u.startsWith(BASE)));
  check("no page or console errors", errors.length === 0, errors.join(" | "));
  check("desktop: no horizontal overflow", await noOverflow(page));
  const wc = await worstButtonContrast(page);
  check("desktop results page: every enabled button/link text has >= 4.5:1 contrast", wc.worst >= 4.5, `${wc.worst} (${wc.who})`);

  // keyboard: skip link first, Enter submits, focus is visibly styled
  await page.goto(BASE);
  check("keyboard: the search box has focus on load", (await page.evaluate(() => document.activeElement?.getAttribute("name"))) === "q");
  let reached = false;
  for (let i = 0; i < 12 && !reached; i++) {
    await page.keyboard.press("Shift+Tab");
    reached = (await page.evaluate(() => document.activeElement?.textContent)) === "Skip to content";
  }
  const focusRing = await page.evaluate(() => {
    const el = document.activeElement;
    const s = el ? getComputedStyle(el) : null;
    return s ? s.outlineStyle !== "none" && parseFloat(s.outlineWidth) >= 2 : false;
  });
  check("keyboard: focus ring is visible on the focused skip link", focusRing);
  await page.keyboard.press("Enter");
  check("keyboard: Shift+Tab reaches the skip link, and it jumps to the main region", reached && (await page.evaluate(() => location.hash)) === "#main");

  // ------------------------------------------------------------------ context explorer
  await page.goto(`${BASE}/context`);
  await page.getByLabel("Query").fill("request validation");
  await page.getByRole("radiogroup", { name: "Context mode" }).getByText("Hybrid", { exact: true }).click();
  await page.getByLabel(/Budget, estimated tokens/).fill("1500");
  await page.getByRole("button", { name: "Fetch evidence" }).click();
  await page.waitForSelector('[data-testid="evidence"]', { timeout: 30000 });
  const stats = await page.locator(".stats").innerText();
  check("context: budget limit/used/remaining come from the response", /Limit\s*1500/.test(stats.replace(/\n/g, " ")) && /Used\s*\d+/.test(stats.replace(/\n/g, " ")), stats.replace(/\n/g, " "));
  const json = await page.getByLabel(/response JSON \(JSON\)/).innerText();
  const parsed = JSON.parse(json);
  check("context: JSON view is the real context/1 response", parsed.schema_version === "context/1" && parsed.budget.limit === 1500 && parsed.budget.used <= 1500);
  check("context: curl example has placeholders only", /\$CONTEXTFORGE_API\/v1\/public\/context/.test(await page.locator("pre.code").first().innerText()));
  await page.screenshot({ path: `${SHOTS}/context-desktop.png`, fullPage: true });
  await page.getByLabel(/Budget, estimated tokens/).fill("64");
  await page.getByRole("button", { name: "Fetch evidence" }).click();
  await page.getByText("No evidence returned").waitFor({ timeout: 30000 });
  check("context: a 64-token budget legitimately returns nothing and says so", true);
  check("context: no overflow", await noOverflow(page));

  // ------------------------------------------------------------------ sources
  await page.goto(`${BASE}/sources`);
  await page.waitForSelector('[data-testid="source"]');
  check("sources: three real sources and readiness", (await page.getByTestId("source").count()) === 3 && (await page.getByText("ready", { exact: true }).count()) >= 1);
  check("sources: pinned commit shown", /Pinned commit/.test(await page.locator("main").innerText()));
  await page.screenshot({ path: `${SHOTS}/sources-desktop.png`, fullPage: true });
  check("sources: no sandbox data on a public page", !/acme|globex|tenant/i.test(await page.locator("main").innerText()));
  await page.context().close();

  // ------------------------------------------------------------------ mobile layout
  const m = await newPage(browser, { width: 390, height: 844 });
  for (const [path, label] of [["/", "search"], ["/context", "context"], ["/sources", "sources"]]) {
    await m.page.goto(`${BASE}${path}`);
    if (path === "/") {
      await m.page.getByRole("searchbox", { name: "Search query" }).fill("dependency injection");
      await m.page.keyboard.press("Enter");
      await m.page.waitForSelector('[data-testid="result"]', { timeout: 30000 });
      await m.page.getByRole("button", { name: /inspect ranking/i }).first().click();
      await m.page.waitForTimeout(300);
      const inView = await m.page.evaluate(() => { const r = document.querySelector("aside[aria-label='Ranking inspector']")?.getBoundingClientRect(); return !!r && r.top < window.innerHeight && r.bottom > 0; });
      check("mobile: opening the inspector brings it into view", inView);
    }
    await m.page.waitForTimeout(500);
    check(`mobile ${label}: no horizontal overflow`, await noOverflow(m.page));
    await m.page.screenshot({ path: `${SHOTS}/${label}-mobile.png`, fullPage: true });
  }
  await m.ctx.close();

  // ------------------------------------------------------------------ controlled API unavailability (isolated second web server)
  altServer = spawn("npx", ["next", "start", "--hostname", "127.0.0.1", "--port", "3100"], { cwd: resolve(root, "web"), env: { ...process.env, CONTEXTFORGE_API_BASE: "http://127.0.0.1:9" }, stdio: "ignore" });
  for (let i = 0; i < 60; i++) { try { if ((await fetch("http://127.0.0.1:3100/api/cf/config")).ok) break; } catch { /* waiting */ } await new Promise((r) => setTimeout(r, 500)); }
  const d = await newPage(browser);
  await d.page.goto("http://127.0.0.1:3100");
  await d.page.getByRole("searchbox", { name: "Search query" }).fill("anything");
  await d.page.keyboard.press("Enter");
  await d.page.getByText("The ContextForge API is not reachable").first().waitFor({ timeout: 20000 });
  check("API down (isolated proxy at :3100 -> closed port): clear error, no results, no fake data", (await d.page.getByTestId("result").count()) === 0);
  await d.ctx.close();

  // ------------------------------------------------------------------ sandbox persona walkthrough (synthetic data)
  const tokenFile = (n) => `${TOKDIR}/smoke-${n}.token`;
  for (const [n, who] of [["bob", "bob"], ["dana", "dana"]]) {
    rmSync(tokenFile(n), { force: true });
    const r = cli("session", "issue", "--tenant", "acme-eng", "--principal", who, "--ttl", "1800", "--token-file", tokenFile(n));
    check(`sandbox: issued a short-lived token for ${who} via the operator CLI`, r.status === 0 && existsSync(tokenFile(n)));
    chmodSync(tokenFile(n), 0o600);
  }
  const tokBob = readFileSync(tokenFile("bob"), "utf8").trim();
  const tokDana = readFileSync(tokenFile("dana"), "utf8").trim();
  const s = await newPage(browser);
  await s.page.goto(`${BASE}/sandbox`);
  await s.page.getByText("Everything here is synthetic and local").waitFor({ timeout: 15000 });
  await s.page.getByLabel("Demo token for session A").fill(tokBob);
  await s.page.getByLabel("Demo token for session B").fill(tokDana);
  await s.page.getByLabel("Sandbox query").fill("scheduler durable queue");
  await s.page.getByRole("button", { name: "Search as both" }).click();
  const secA = s.page.getByRole("region", { name: "Session A" });
  const secB = s.page.getByRole("region", { name: "Session B" });
  await secA.getByTestId("sandbox-result").first().waitFor({ timeout: 30000 });
  await secB.getByTestId("sandbox-result").first().waitFor({ timeout: 30000 });
  const aText = await secA.innerText();
  const bText = await secB.innerText();
  check("sandbox: persona A (bob, project-atlas) sees the project ticket", aText.includes("sandbox_ticket:atlas/142"));
  check("sandbox: persona B (dana, no groups) does not", !bText.includes("sandbox_ticket:atlas/142") && !bText.includes("atlas/150"));
  check("sandbox: every sandbox URL is a non-navigable label", (await s.page.locator('[data-testid="sandbox-result"] a').count()) === 0);
  const wcs = await worstButtonContrast(s.page);
  check("sandbox page: every enabled button/link text has >= 4.5:1 contrast", wcs.worst >= 4.5, `${wcs.worst} (${wcs.who})`);
  await s.page.screenshot({ path: `${SHOTS}/sandbox-desktop.png`, fullPage: true });
  await secA.getByRole("button", { name: /capture as “before”/i }).click();

  const removed = cli("access", "member-remove", "--tenant", "acme-eng", "--group", "project-atlas", "--principal", "bob");
  check("sandbox: operator removes bob from project-atlas (CLI)", removed.status === 0);
  await s.page.getByRole("button", { name: "Search as A" }).click();
  await secA.getByTestId("diff").waitFor({ timeout: 30000 });
  const diffText = await secA.getByTestId("diff").innerText();
  check("sandbox: before/after shows the ticket no longer returned, with no reindex", /atlas\/142[\s\S]*not returned now/.test(diffText), diffText.replace(/\s+/g, " "));
  cli("access", "member-add", "--tenant", "acme-eng", "--group", "project-atlas", "--principal", "bob");
  await s.page.getByRole("button", { name: "Search as A" }).click();
  await s.page.waitForTimeout(800);
  check("sandbox: recovery restores access at the next request", (await secA.innerText()).includes("sandbox_ticket:atlas/142"));

  // storage / URL / DOM hygiene
  const htmlWithoutPasswordFields = await s.page.evaluate(() => { const c = document.documentElement.cloneNode(true); c.querySelectorAll("input[type=password]").forEach((i) => i.remove()); return c.outerHTML; });
  check("sandbox: the token appears nowhere in the DOM outside the password inputs, nor in the URL", !htmlWithoutPasswordFields.includes(tokBob) && !htmlWithoutPasswordFields.includes(tokDana) && !s.page.url().includes("cfs_"));
  check("sandbox: no request carried a token in its URL", s.requests.every((u) => !u.includes("cfs_")));
  const stor = await s.page.evaluate(() => JSON.stringify({ l: { ...localStorage }, s: { ...sessionStorage } }) + document.cookie);
  check("sandbox: web storage and cookies hold no token", !stor.includes("cfs_"));
  const attrHolders = await s.page.evaluate((t) => [...document.querySelectorAll("*")].filter((el) => [...el.attributes].some((a) => a.value.includes(t))).map((el) => `${el.tagName}:${el.getAttribute("type")}`), tokBob);
  check("sandbox: the secret exists only inside password inputs", attrHolders.every((h) => h.endsWith(":password")), attrHolders.join(","));

  // revoke -> session rejected, token cleared
  const rev = cli("session", "revoke-principal", "--tenant", "acme-eng", "--principal", "bob");
  check("sandbox: operator revokes bob's sessions (CLI)", rev.status === 0);
  await s.page.getByRole("button", { name: "Search as A" }).click();
  await secA.getByText("Authentication required").waitFor({ timeout: 15000 });
  check("sandbox: revoked session is rejected and the token field is cleared", (await s.page.getByLabel("Demo token for session A").inputValue()) === "");
  check("sandbox: session B is unaffected by A's revocation", (await s.page.getByLabel("Demo token for session B").inputValue()) === tokDana);
  await s.page.reload();
  await s.page.getByText("Everything here is synthetic and local").waitFor();
  check("sandbox: reload clears every token", (await s.page.getByLabel("Demo token for session B").inputValue()) === "");
  check("sandbox: no page errors", s.errors.length === 0, s.errors.join(" | "));
  await s.ctx.close();

  // Visual gate: viewport images, both system themes, desktop and narrow mobile.
  // No token entry or sandbox mutation in this matrix; previous tests cover the actual scenarios.
  for (const scheme of ["light", "dark"]) {
    for (const [width, height] of [[1280, 900], [390, 844], [320, 760]]) {
      const v = await newPage(browser, { width, height });
      try {
        await v.page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
        for (const [path, label] of [["/", "landing"], ["/context", "context"], ["/sources", "sources"], ["/sandbox", "sandbox"]]) {
          await v.page.goto(`${BASE}${path}`);
          if (label === "landing") await v.page.getByText(/documentation sections from/).waitFor();
          if (label === "sources") await v.page.getByTestId("source").first().waitFor();
          if (label === "sandbox") await v.page.getByText("Everything here is synthetic and local").waitFor();
          if (label === "context") {
            await v.page.getByLabel("Query").fill("request validation");
            await v.page.getByRole("button", { name: "Fetch evidence" }).click();
            await v.page.getByTestId("evidence").first().waitFor();
          }
          check(`visual ${scheme} ${width}: ${label} has no horizontal overflow`, await noOverflow(v.page));
          const ap = await auditPage(v.page);
          check(`a11y ${scheme} ${width}: ${label} structure, names, targets, inline emphasis, text contrast`, ap.length === 0, ap.join("; "));
          const contrast = await worstButtonContrast(v.page);
          check(`visual ${scheme} ${width}: ${label} enabled button/link contrast`, contrast.worst >= 4.5, JSON.stringify(contrast));
          if (width !== 320) await v.page.screenshot({ path: `${SHOTS}/polish-${label}-${width}-${scheme}.png`, fullPage: false });
          if (label === "landing") {
            await v.page.getByRole("button", { name: "dependency injection" }).click();
            await v.page.getByTestId("result").first().waitFor();
            await v.page.getByRole("button", { name: /inspect ranking/i }).first().click();
            await v.page.getByRole("complementary", { name: "Ranking inspector" }).waitFor();
            check(`visual ${scheme} ${width}: search with inspector has no overflow`, await noOverflow(v.page));
            const ar = await auditPage(v.page);
            check(`a11y ${scheme} ${width}: results + ranking inspector`, ar.length === 0, ar.join("; "));
            if (width !== 320) await v.page.screenshot({ path: `${SHOTS}/polish-ranking-${width}-${scheme}.png`, fullPage: false });
          }
        }
        check(`visual ${scheme} ${width}: no page errors`, v.errors.length === 0, v.errors.join(" | "));
      } finally {
        await v.ctx.close();
      }
    }
  }

  // ---------------------------------------------------------------- keyboard-only operation (desktop, light)
  {
    const k = await newPage(browser);
    await k.page.emulateMedia({ colorScheme: "light" });
    await k.page.goto(BASE);
    await k.page.getByText(/documentation sections from/).waitFor();
    await k.page.locator("body").click({ position: { x: 5, y: 5 } });
    await k.page.keyboard.press("Control+k");
    check("keyboard: Ctrl+K focuses the search box", (await k.page.evaluate(() => document.activeElement?.getAttribute("name"))) === "q");
    await k.page.keyboard.type("dependency injection");
    await k.page.keyboard.press("Enter");
    await k.page.getByTestId("result").first().waitFor({ timeout: 30000 });
    const insp = k.page.getByRole("button", { name: /inspect ranking/i }).first();
    await insp.focus();
    await k.page.keyboard.press("Enter");
    const panel = k.page.getByRole("complementary", { name: "Ranking inspector" });
    await panel.waitFor();
    check("keyboard: Enter on Inspect opens the inspector and moves focus into it", await k.page.evaluate(() => !!document.activeElement?.closest("aside[aria-label='Ranking inspector']")));
    await panel.getByRole("button", { name: /close inspector/i }).focus();
    await k.page.keyboard.press("Enter");
    await k.page.waitForTimeout(200);
    check("keyboard: closing the inspector returns focus to the result's Inspect button", await k.page.evaluate(() => /inspect/i.test(document.activeElement?.textContent ?? "")));
    // radio groups are operable with arrow keys
    await k.page.getByRole("radio", { name: "Keyword" }).focus();
    await k.page.keyboard.press("ArrowRight");
    check("keyboard: arrow keys change the retrieval mode", await k.page.getByRole("radio", { name: "Semantic" }).isChecked());
    const ap = await auditPage(k.page);
    check("a11y keyboard session: audit clean", ap.length === 0, ap.join("; "));
    await k.ctx.close();
  }

  // ---------------------------------------------------------------- sandbox functionality in dark mode on a phone-sized screen
  {
    const dtoken = `${TOKDIR}/smoke-visual.token`;
    rmSync(dtoken, { force: true });
    const issued = cli("session", "issue", "--tenant", "acme-eng", "--principal", "bob", "--ttl", "1800", "--token-file", dtoken);
    check("sandbox (dark, 390px): issued a token via the operator CLI", issued.status === 0 && existsSync(dtoken));
    chmodSync(dtoken, 0o600);
    const tk = readFileSync(dtoken, "utf8").trim();
    const d = await newPage(browser, { width: 390, height: 844 });
    await d.page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
    await d.page.goto(`${BASE}/sandbox`);
    await d.page.getByText("Everything here is synthetic and local").waitFor();
    await d.page.getByLabel("Demo token for session A").fill(tk);
    await d.page.getByLabel("Sandbox query").fill("scheduler durable queue");
    await d.page.getByRole("button", { name: "Search as A" }).click();
    const secA = d.page.getByRole("region", { name: "Session A" });
    await secA.getByTestId("sandbox-result").first().waitFor({ timeout: 30000 });
    check("sandbox (dark, 390px): permission-filtered results render", (await secA.innerText()).includes("sandbox_ticket:atlas/142"));
    check("sandbox (dark, 390px): no horizontal overflow with results", await noOverflow(d.page));
    const as = await auditPage(d.page);
    check("a11y sandbox dark 390 with results: audit clean", as.length === 0, as.join("; "));
    await d.page.screenshot({ path: `${SHOTS}/polish-sandbox-results-390-dark.png`, fullPage: false });
    await d.page.getByRole("tab", { name: "Context evidence" }).click();
    await d.page.getByLabel("Query").first().fill("scheduler queue");
    await d.page.getByRole("button", { name: "Fetch evidence" }).first().click();
    await d.page.getByTestId("evidence").first().waitFor({ timeout: 30000 });
    check("sandbox (dark, 390px): context evidence is synthetic-labelled", /Synthetic/.test(await d.page.getByTestId("evidence").first().innerText()));
    const ac = await auditPage(d.page);
    check("a11y sandbox context dark 390: audit clean", ac.length === 0, ac.join("; "));
    check("sandbox (dark, 390px): no page errors", d.errors.length === 0, d.errors.join(" | "));
    await d.ctx.close();
    cli("session", "revoke-principal", "--tenant", "acme-eng", "--principal", "bob");
    rmSync(dtoken, { force: true });
  }
} finally {
  await browser.close();
  altServer?.kill();
  for (const n of ["bob", "dana"]) rmSync(`${TOKDIR}/smoke-${n}.token`, { force: true });
  cli("session", "revoke-principal", "--tenant", "acme-eng", "--principal", "bob");
  cli("session", "revoke-principal", "--tenant", "acme-eng", "--principal", "dana");
  cli("access", "member-add", "--tenant", "acme-eng", "--group", "project-atlas", "--principal", "bob");
}
const failed = checks.filter((c) => !c.ok);
process.stdout.write(`${JSON.stringify({ total: checks.length, passed: checks.length - failed.length, failed: failed.map((f) => f.name) }, null, 1)}\n`);
process.exit(failed.length ? 1 : 0);
