// Live browser check of the PUBLIC (documentation-only) profile: API :8100 + web :3100 started by
// scripts/public-profile.sh. Real queries, real stack, no tokens. Asserts that the sandbox does not
// exist on this profile (UI, proxy routes and API), that no issue content or filter is offered, and the
// usual layout/accessibility basics in both themes at desktop and phone width.
import { chromium } from "playwright-core";

const BASE = process.env.CF_WEB ?? "http://127.0.0.1:3100";
const API = process.env.CF_API ?? "http://127.0.0.1:8100";
const checks = [];
const check = (name, ok, detail = "") => {
  checks.push({ name, ok: Boolean(ok) });
  process.stderr.write(`${ok ? "PASS" : "FAIL"}  ${name}${ok || !detail ? "" : `  -> ${String(detail).slice(0, 200)}`}\n`);
};
const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
  for (const [scheme, width, height] of [["light", 1280, 900], ["dark", 1280, 900], ["light", 390, 844], ["dark", 390, 844]]) {
    const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: scheme });
    const page = await ctx.newPage();
    const errors = [];
    const reqs = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
    page.on("request", (r) => reqs.push(r.url()));
    const tag = `${scheme} ${width}`;
    await page.goto(BASE);
    await page.getByText(/documentation sections from/).waitFor({ timeout: 20000 });
    check(`[${tag}] no Sandbox navigation entry`, (await page.getByRole("link", { name: /sandbox/i }).count()) === 0);
    check(`[${tag}] no issue filter or issue wording on the landing page`, !/issue/i.test(await page.locator("main").innerText()));
    check(`[${tag}] source-type filter offers only documentation`, (await page.getByLabel("Source type").locator("option").allInnerTexts()).join("|") === "All sources|Documentation");
    for (const [mode, q] of [["Keyword", "dependency injection"], ["Semantic", "how to validate request bodies"], ["Hybrid", "k-NN vector search filter"]]) {
      await page.getByRole("searchbox", { name: "Search query" }).fill(q);
      await page.getByRole("radiogroup", { name: "Retrieval mode" }).getByText(mode, { exact: true }).click();
      await page.keyboard.press("Enter");
      await page.getByTestId("result").first().waitFor({ timeout: 30000 });
      const types = await page.locator('[data-testid="result"]').evaluateAll((els) => els.map((e) => e.textContent ?? ""));
      check(`[${tag}] ${mode}: verified documentation results only`, types.length > 0 && types.every((t) => !/Issue · local-only/.test(t)));
    }
    const widthOk = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
    check(`[${tag}] no horizontal overflow`, widthOk);
    await page.goto(`${BASE}/sources`);
    await page.getByTestId("source").first().waitFor();
    await page.getByText("ready", { exact: true }).first().waitFor({ timeout: 20000 });
    check(`[${tag}] sources page lists the two pinned documentation snapshots only`, (await page.getByTestId("source").count()) === 2 && !/incremental sync|local-only/.test(await page.locator("main").innerText()));
    check(`[${tag}] readiness shows the generic profile check and nothing about other corpora`, /public profile verified/.test(await page.locator("main").innerText()) && !/sandbox|tenant|acme|globex/i.test(await page.locator("main").innerText()));
    await page.goto(`${BASE}/sandbox`);
    await page.getByText(/not enabled on this server/).waitFor();
    check(`[${tag}] /sandbox page says it is disabled and offers no token field`, (await page.getByLabel(/Demo token/).count()) === 0);
    await page.goto(`${BASE}/context`);
    await page.getByLabel("Query").fill("request validation");
    await page.getByRole("button", { name: "Fetch evidence" }).click();
    await page.getByTestId("evidence").first().waitFor({ timeout: 30000 });
    check(`[${tag}] Context API works on the public profile`, true);
    check(`[${tag}] no request left the origin`, reqs.every((u) => u.startsWith(BASE)));
    check(`[${tag}] no page/console errors`, errors.length === 0, errors.join(" | "));
    await ctx.close();
  }
  // protocol level: the proxy and the API have no sandbox surface at all
  const probes = [
    [`${BASE}/api/cf/sandbox/search?q=x`, { headers: { "x-cf-demo-token": "cfs_" + "a".repeat(43) } }],
    [`${API}/v1/sandbox/search?q=x`, { headers: { authorization: "Bearer cfs_" + "a".repeat(43) } }],
    [`${API}/v1/sandbox/context`, { method: "POST", headers: { "content-type": "application/json" }, body: "{\"query\":\"x\"}" }],
  ];
  for (const [url, init] of probes) {
    const r = await fetch(url, init);
    check(`protocol: ${new URL(url).pathname} is not served (${r.status})`, [404, 405].includes(r.status));
  }
  const cfg = await (await fetch(`${BASE}/api/cf/config`)).json();
  check("proxy config: sandboxEnabled=false, profile=public", cfg.sandboxEnabled === false && cfg.profile === "public");
  const ready = await (await fetch(`${API}/readyz`)).json();
  check("API readiness exposes only generic checks", JSON.stringify(Object.keys(ready.checks).sort()) === JSON.stringify(["database", "profile", "search"]));
} finally {
  await browser.close();
}
const failed = checks.filter((c) => !c.ok);
process.stdout.write(`${JSON.stringify({ total: checks.length, passed: checks.length - failed.length, failed: failed.map((f) => f.name) }, null, 1)}\n`);
process.exit(failed.length ? 1 : 0);
