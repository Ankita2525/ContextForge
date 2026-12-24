// Engine tests. All corpora below are SYNTHETIC test data (not documentation text).
import { describe, expect, it } from "vitest";
import { analyze, analyzeTerms, queryTerms, STOPWORDS } from "../src/engine/analyzer";
import { DEFAULT_PARAMS, buildIndexJson, explain, idf, search, toSearchIndex } from "../src/engine/bm25";
import { porterStem } from "../src/engine/porter";
import { buildSnippet, highlight } from "../src/engine/snippet";

describe("porter stemmer (vectors from Porter's 1980 paper)", () => {
  const cases: Array<[string, string]> = [
    ["caresses", "caress"], ["ponies", "poni"], ["ties", "ti"], ["caress", "caress"], ["cats", "cat"],
    ["feed", "feed"], ["agreed", "agre"], ["plastered", "plaster"], ["bled", "bled"], ["motoring", "motor"],
    ["sing", "sing"], ["conflated", "conflat"], ["troubled", "troubl"], ["sized", "size"], ["hopping", "hop"],
    ["falling", "fall"], ["hissing", "hiss"], ["fizzed", "fizz"], ["failing", "fail"], ["filing", "file"],
    ["happy", "happi"], ["sky", "sky"], ["relational", "relat"], ["conditional", "condit"], ["rational", "ration"],
    ["digitizer", "digit"], ["operator", "oper"], ["feudalism", "feudal"], ["decisiveness", "decis"],
    ["hopefulness", "hope"], ["callousness", "callous"], ["formaliti", "formal"], ["sensitiviti", "sensit"],
    ["triplicate", "triplic"], ["formative", "form"], ["electriciti", "electr"], ["electrical", "electr"],
    ["hopeful", "hope"], ["goodness", "good"], ["revival", "reviv"], ["allowance", "allow"],
    ["inference", "infer"], ["airliner", "airlin"], ["adjustable", "adjust"], ["irritant", "irrit"],
    ["replacement", "replac"], ["adjustment", "adjust"], ["dependent", "depend"], ["adoption", "adopt"],
    ["communism", "commun"], ["activate", "activ"], ["effective", "effect"], ["probate", "probat"],
    ["rate", "rate"], ["cease", "ceas"], ["controll", "control"], ["roll", "roll"],
  ];
  it.each(cases)("%s -> %s", (w, s) => expect(porterStem(w)).toBe(s));
  it("leaves very short words alone", () => expect(porterStem("is")).toBe("is"));
});

describe("analyzer", () => {
  it("lower-cases, removes stop words and stems", () => {
    expect(analyzeTerms("The Running of the dependencies")).toEqual(["run", "depend"]);
  });
  it("keeps an identifier and also yields its parts", () => {
    expect(analyzeTerms("response_model_exclude_unset")).toEqual([
      "response_model_exclude_unset", "respons", "model", "exclud", "unset",
    ]);
    expect(analyzeTerms("BackgroundTasks")).toEqual(["backgroundtask", "background", "task"]);
    expect(analyzeTerms("OAuth2PasswordRequestForm")).toContain("password");
  });
  it("drops one-letter terms except digits, and over-long terms", () => {
    expect(analyzeTerms("x 7 ab")).toEqual(["7", "ab"]);
    expect(analyzeTerms("a".repeat(65))).toEqual([]);
  });
  it("splits possessives and hyphens, never producing empty terms", () => {
    expect(analyzeTerms("FastAPI's k-NN")).toEqual(["fastapi", "fast", "api", "nn"]);
  });
  it("has the 33 Lucene English stop words", () => expect(STOPWORDS.size).toBe(33));
  it("reports the span of the original word for every term", () => {
    const text = "see Response_Model here";
    const toks = analyze(text);
    expect(toks.every((t) => text.slice(t.start, t.end) === "see" || text.slice(t.start, t.end) === "Response_Model" || text.slice(t.start, t.end) === "here")).toBe(true);
    expect(toks.some((t) => t.term === "response_model" && text.slice(t.start, t.end) === "Response_Model")).toBe(true);
  });
  it("handles non-ASCII text and empty input", () => {
    // the stemmer is ASCII-only by design: non-ASCII words are indexed unstemmed
    expect(analyzeTerms("naïve Straße 数据")).toEqual(["naïve", "straße", "数据"]);
    expect(analyze("")).toEqual([]);
    expect(analyze("   \n\t ")).toEqual([]);
  });
  it("query terms are unique and sorted regardless of word order", () => {
    expect(queryTerms("zebra apple zebra")).toEqual(queryTerms("apple zebra"));
    expect(queryTerms("zebra apple")).toEqual(["appl", "zebra"]);
  });
  it("is linear-time on hostile input", () => {
    const t0 = performance.now();
    analyze("a_".repeat(50_000) + "é".repeat(50_000) + "AbCdEf".repeat(20_000));
    expect(performance.now() - t0).toBeLessThan(2000);
  });
});

// ---- a small synthetic corpus -----------------------------------------------------------
const CORPUS = [
  { title: "Widgets › Overview", content: "Widgets are small gadgets. A widget has a name and a colour." },
  { title: "Gadgets › Overview", content: "Gadgets are devices. Widgets can be attached to a gadget." },
  { title: "Colours › Palette", content: "The palette lists every colour. Colour names are lower case." },
  { title: "Errors › Timeout", content: "A timeout error means the widget did not answer in time." },
  { title: "Constructor › Notes", content: "The constructor builds the object. __proto__ is not special here." },
  { title: "Empty", content: "" },
];
const ix = toSearchIndex(buildIndexJson(CORPUS));

describe("BM25F ranking", () => {
  it("ranks the section about the query first and reports exact totals", () => {
    const r = search(ix, "colour palette");
    expect(r.hits.map((h) => h.doc)).toEqual([2, 0]); // doc 2 matches both terms, doc 0 only "colour"
    expect(r.total).toBe(2);
    expect(r.known).toEqual(["colour", "palett"]);
    expect(r.unknown).toEqual([]);
  });
  it("reports unknown terms and returns nothing for them", () => {
    const r = search(ix, "zzzunknown");
    expect(r.total).toBe(0);
    expect(r.hits).toEqual([]);
    expect(r.unknown).toEqual(["zzzunknown"]);
  });
  it("empty or stop-word-only queries match nothing", () => {
    expect(search(ix, "").total).toBe(0);
    expect(search(ix, "the of and").terms).toEqual([]);
  });
  it("is deterministic and independent of word order", () => {
    const a = search(ix, "widget colour name");
    const b = search(ix, "name colour widget");
    expect(b).toEqual(a);
    expect(search(ix, "widget colour name")).toEqual(a);
  });
  it("breaks score ties by section order", () => {
    const tie = toSearchIndex(buildIndexJson([{ title: "t", content: "same" }, { title: "t", content: "same" }]));
    expect(search(tie, "same").hits.map((h) => h.doc)).toEqual([0, 1]);
  });
  it("a filter changes what is listed, never a score", () => {
    const all = search(ix, "widget gadget", { limit: 50 });
    const only = search(ix, "widget gadget", { limit: 50, filter: (d) => d % 2 === 1 });
    const expected = all.hits.filter((h) => h.doc % 2 === 1);
    expect(only.hits).toEqual(expected);
    expect(only.total).toBe(expected.length);
  });
  it("pages through results consistently", () => {
    const full = search(ix, "widget gadget colour", { limit: 50 }).hits;
    const p1 = search(ix, "widget gadget colour", { limit: 2, offset: 0 }).hits;
    const p2 = search(ix, "widget gadget colour", { limit: 2, offset: 2 }).hits;
    expect([...p1, ...p2]).toEqual(full.slice(0, 4));
  });
  it("treats words like constructor and __proto__ as ordinary data", () => {
    expect(search(ix, "constructor").hits[0]?.doc).toBe(4);
    expect(search(ix, "__proto__").hits[0]?.doc).toBe(4);
    // Object.prototype member names must not resolve to anything through the postings map
    const q = "tostring hasownproperty valueof isprototypeof";
    expect(() => search(ix, q)).not.toThrow();
    expect(search(ix, q).total).toBe(0);
    expect(search(ix, q).unknown.length).toBe(4);
  });
  it("explain() contributions sum exactly to the search score", () => {
    const q = "widget colour name gadget";
    for (const h of search(ix, q, { limit: 50 }).hits) {
      const e = explain(ix, q, h.doc);
      expect(e.score).toBeCloseTo(h.score, 12);
      expect(e.rows.length).toBe(h.matched);
    }
  });
  it("matches an independent brute-force BM25F on every query and document", () => {
    const p = DEFAULT_PARAMS;
    const docs = CORPUS.map((s) => ({ t: analyzeTerms(s.title), b: analyzeTerms(s.content) }));
    const avgT = docs.reduce((s, d) => s + d.t.length, 0) / docs.length;
    const avgB = docs.reduce((s, d) => s + d.b.length, 0) / docs.length;
    for (const q of ["widget", "colour palette", "timeout error widget", "gadgets attached", "overview", "name"]) {
      const terms = queryTerms(q);
      const brute = docs.map((d, i) => {
        let score = 0;
        for (const t of terms) {
          const df = docs.filter((x) => x.t.includes(t) || x.b.includes(t)).length;
          if (df === 0) continue;
          const tfT = d.t.filter((x) => x === t).length;
          const tfB = d.b.filter((x) => x === t).length;
          if (tfT + tfB === 0) continue;
          const tp = (p.wTitle * tfT) / (1 - p.bTitle + (p.bTitle * d.t.length) / avgT) + (p.wBody * tfB) / (1 - p.bBody + (p.bBody * d.b.length) / avgB);
          score += idf(docs.length, df) * tp / (p.k1 + tp);
        }
        return { i, score };
      }).filter((x) => x.score > 0).sort((a, b) => b.score - a.score || a.i - b.i);
      const got = search(ix, q, { limit: 50 });
      expect(got.hits.map((h) => h.doc)).toEqual(brute.map((x) => x.i));
      got.hits.forEach((h, k) => expect(h.score).toBeCloseTo(brute[k]?.score ?? NaN, 10));
    }
  });
  it("rare terms outweigh common ones (idf)", () => {
    expect(idf(100, 1)).toBeGreaterThan(idf(100, 50));
    expect(idf(100, 100)).toBeGreaterThan(0);
  });
});

describe("snippets render as data", () => {
  it("marks matched words and keeps the match inside the window", () => {
    const text = "x ".repeat(300) + "the widget colour appears here " + "y ".repeat(300);
    const s = buildSnippet(text, new Set(["widget", "colour"]));
    expect(s.segments.some((g) => g.mark && g.text === "widget")).toBe(true);
    expect(s.leading).toBe(true);
    expect(s.trailing).toBe(true);
    expect(s.segments.map((g) => g.text).join("").length).toBeLessThanOrEqual(300);
  });
  it("never produces markup: angle brackets stay text", () => {
    const s = buildSnippet("<script>alert(1)</script> widget <img src=x onerror=1>", new Set(["widget"]));
    const joined = s.segments.map((g) => g.text).join("");
    expect(joined).toContain("<script>");
    expect(s.segments.filter((g) => g.mark).map((g) => g.text)).toEqual(["widget"]);
  });
  it("falls back to the start of the text when nothing in the body matches", () => {
    const s = buildSnippet("alpha beta gamma", new Set(["zeta"]));
    expect(s.leading).toBe(false);
    expect(s.segments.some((g) => g.mark)).toBe(false);
  });
  it("highlights title words", () => {
    expect(highlight("Widgets › Overview", new Set(["widget"])).filter((g) => g.mark)[0]?.text).toBe("Widgets");
    expect(buildSnippet("", new Set(["a"])).segments).toEqual([]);
  });
});
