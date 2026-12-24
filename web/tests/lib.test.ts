import { describe, expect, it } from "vitest";
import { formatUtc, shortId, sourceLabel } from "@/lib/format";
import { rrfBreakdown } from "@/lib/rrf";
import { decodeEntities, parseSnippet, safeHref } from "@/lib/safe";
import { ContextResponseSchema, SearchResponseSchema, SourcesResponseSchema } from "@/lib/schemas";
import { contextResponse, searchResponse, sourcesResponse } from "./fixtures/data";

describe("parseSnippet (backend escaped fragment -> text + <mark> only)", () => {
  it("splits marks and decodes only the backend's five entities", () => {
    expect(parseSnippet("a <mark>b</mark> &amp; c &lt;x&gt; &quot;q&quot; &#x27;s&#39;")).toEqual([
      { text: "a ", mark: false },
      { text: "b", mark: true },
      { text: ' & c <x> "q" \'s\'', mark: false },
    ]);
  });
  it("never produces an element: other tags stay literal text", () => {
    const segs = parseSnippet('<img src=x onerror=alert(1)><script>boom()</script><mark>ok</mark><a href="javascript:1">');
    expect(segs.map((s) => s.text).join("")).toBe('<img src=x onerror=alert(1)><script>boom()</script>ok<a href="javascript:1">');
    expect(segs.filter((s) => s.mark).map((s) => s.text)).toEqual(["ok"]);
  });
  it("tolerates unterminated, nested and stray mark tags", () => {
    expect(parseSnippet("<mark>open").map((s) => [s.text, s.mark])).toEqual([["open", true]]);
    expect(parseSnippet("</mark>x<mark><mark>y</mark>z").map((s) => s.mark)).toEqual([false, true, false]);
    expect(parseSnippet("")).toEqual([]);
  });
  it("does not double-decode", () => {
    expect(decodeEntities("&amp;lt;")).toBe("&lt;");
  });
});

describe("safeHref", () => {
  it("allows https on the allowlisted host only", () => {
    expect(safeHref("https://github.com/fastapi/fastapi/blob/abc/x.md")).toMatchObject({ kind: "link", host: "github.com" });
  });
  it.each([
    "http://github.com/x", "javascript:alert(1)", "data:text/html,<script>1</script>", "https://evil.example/x",
    "https://github.com.evil.example/x", "https://user:pw@github.com/x", "https://github.com:8443/x", "//github.com/x", "not a url", "",
  ])("blocks %s", (u) => {
    expect(safeHref(u).kind).toBe("blocked");
  });
  it("treats .invalid sandbox URLs as non-navigable labels", () => {
    const h = safeHref("https://sandbox.contextforge.invalid/acme-eng/eng/deploy-runbook");
    expect(h).toEqual({ kind: "synthetic", label: "sandbox.contextforge.invalid/acme-eng/eng/deploy-runbook" });
  });
});

describe("schemas", () => {
  it("accept the real contract shapes and drop unknown fields", () => {
    const withExtra = { ...searchResponse(), surprise: { secret: 1 } };
    const parsed = SearchResponseSchema.parse(withExtra);
    expect("surprise" in parsed).toBe(false);
    expect(ContextResponseSchema.safeParse(contextResponse()).success).toBe(true);
    expect(SourcesResponseSchema.safeParse(sourcesResponse).success).toBe(true);
  });
  it.each([
    ["wrong schema_version", { schema_version: "search/1" }],
    ["unverified status", { verification: { status: "not_performed", verified_at: "x", semantics: "" } }],
    ["results not an array", { results: "nope" }],
    ["negative count", { count: -1 }],
    ["has_more missing", { has_more: undefined }],
  ])("reject malformed search responses: %s", (_n, patch) => {
    expect(SearchResponseSchema.safeParse({ ...searchResponse(), ...patch }).success).toBe(false);
  });
  it("reject a malformed result item and a malformed evidence item", () => {
    const bad = searchResponse();
    (bad.results[0] as unknown as { ranking: unknown }).ranking = { lexical_rank: "1" };
    expect(SearchResponseSchema.safeParse(bad).success).toBe(false);
    const ctx = contextResponse();
    (ctx.evidence[0] as unknown as { citation: unknown }).citation = null;
    expect(ContextResponseSchema.safeParse(ctx).success).toBe(false);
  });
});

describe("rrfBreakdown", () => {
  it("recomputes 1/(k+rank) per arm from the server's k and ranks", () => {
    const r = searchResponse().results[0]!;
    const b = rrfBreakdown(r.ranking, 60)!;
    expect(b.terms.map((t) => t.arm)).toEqual(["lexical", "vector"]);
    expect(b.sum).toBeCloseTo(1 / 61 + 1 / 62, 12);
    expect(b.delta).toBeLessThan(1e-12);
  });
  it("returns null without a fused score or k, and skips an absent arm", () => {
    const r = searchResponse().results[0]!;
    expect(rrfBreakdown({ ...r.ranking, fused_score: null }, 60)).toBeNull();
    expect(rrfBreakdown(r.ranking, null)).toBeNull();
    const one = rrfBreakdown({ ...r.ranking, vector_rank: null, vector_score: null, fused_score: 1 / 61 }, 60)!;
    expect(one.terms).toHaveLength(1);
  });
});

describe("format", () => {
  it("formats UTC deterministically and reports unknown rather than guessing", () => {
    expect(formatUtc("2026-12-23T21:27:46.042583Z", true)).toBe("2026-12-23 21:27:46 UTC");
    expect(formatUtc("2026-12-23T21:27:46Z")).toBe("2026-12-23 21:27 UTC");
    expect(formatUtc(null)).toBe("unknown");
    expect(formatUtc("garbage")).toBe("unknown");
  });
  it("labels sources and shortens ids", () => {
    expect(sourceLabel("gitdocs:fastapi/fastapi")).toBe("Documentation · fastapi/fastapi");
    expect(sourceLabel("github:fastapi/fastapi")).toBe("Issues · fastapi/fastapi");
    expect(shortId("abcdefghijklmnop", 6)).toBe("abcdef…");
  });
});
