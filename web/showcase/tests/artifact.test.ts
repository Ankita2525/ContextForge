// Artifact, builder and loader tests over a SYNTHETIC artifact (see fixture.ts).
import { webcrypto } from "node:crypto";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { buildArtifact, verifyArtifact } from "../src/builder/build.ts";
import { ArtifactError, validateDocs, validateEvidence, validateIndex, validateManifest } from "../src/engine/artifact.ts";
import { EngineCore } from "../src/engine/core.ts";
import { BASE, SYNTH_EVIDENCE, SYNTH_EXPORT, SYNTH_NOTICES, buildSynthetic, memoryFetch } from "./fixture.ts";

beforeAll(() => { vi.stubGlobal("crypto", webcrypto); });
afterEach(() => vi.unstubAllGlobals());
const clone = <T,>(x: T): T => structuredClone(x);
const dec = (b: Uint8Array) => JSON.parse(new TextDecoder().decode(b));
const enc = (o: unknown) => new TextEncoder().encode(JSON.stringify(o));

async function loadWith(files: Record<string, Uint8Array>) {
  vi.stubGlobal("crypto", webcrypto);
  const core = new EngineCore();
  await core.load(BASE, memoryFetch(files));
  return core;
}
async function failure(files: Record<string, Uint8Array>): Promise<ArtifactError> {
  try {
    await loadWith(files);
  } catch (e) {
    if (e instanceof ArtifactError) return e;
    throw e;
  }
  throw new Error("expected the load to fail");
}

describe("builder", () => {
  it("builds a clean, independently verified artifact", () => {
    const b = buildSynthetic();
    expect(b.problems).toEqual([]);
    expect(b.manifest.counts).toMatchObject({ sections: 4, documents: 3 });
    expect(b.manifest.version).toBe(`snapshot-v1-${"ab".repeat(6)}`);
  });
  it("is byte-for-byte deterministic for the same inputs", () => {
    const a = buildArtifact(SYNTH_EXPORT, SYNTH_NOTICES, SYNTH_EVIDENCE, "2026-02-01T00:00:00Z");
    const b = buildArtifact(SYNTH_EXPORT, SYNTH_NOTICES, SYNTH_EVIDENCE, "2026-02-01T00:00:00Z");
    expect(Object.keys(a.files)).toEqual(Object.keys(b.files));
    for (const k of Object.keys(a.files)) expect(Buffer.from(a.files[k]!).equals(Buffer.from(b.files[k]!))).toBe(true);
  });
  it("refuses an unknown export schema", () => {
    expect(() => buildArtifact({ ...SYNTH_EXPORT, schema: "other" }, SYNTH_NOTICES, SYNTH_EVIDENCE, "2026-02-01T00:00:00Z")).toThrow();
  });
  it("review flags a tampered index term, an extra file and changed text", () => {
    const { files, manifest } = buildSynthetic();
    const ix = dec(files[manifest.files.index.name]!);
    const [k] = Object.keys(ix.terms);
    ix.terms["injected"] = ix.terms[k!];
    delete ix.terms[k!];
    const tampered = { ...files, [manifest.files.index.name]: enc(ix) };
    expect(verifyArtifact(tampered, SYNTH_EXPORT).join()).toMatch(/integrity/); // hash no longer matches
    expect(verifyArtifact({ ...files, "extra.json": enc({}) }, SYNTH_EXPORT)).toContain("unexpected_file");
    const changed = clone(SYNTH_EXPORT);
    changed.sections[0]!.content = "Different text.";
    expect(verifyArtifact(files, changed).some((p) => p.startsWith("section_differs"))).toBe(true);
    const other = { ...clone(SYNTH_EXPORT), fingerprint_sha256: "cd".repeat(32) };
    expect(verifyArtifact(files, other)).toContain("fingerprint");
  });
  it("review proves the index holds only terms derived from the shipped text", () => {
    // rebuild the artifact with an index that has an extra term but a VALID hash: only the
    // derivation check can catch it
    const b = buildSynthetic();
    const ix = dec(b.files[b.manifest.files.index.name]!);
    ix.terms["secretterm"] = [0, 1, 0];
    const bytes = enc(ix);
    const { createHash } = require("node:crypto") as typeof import("node:crypto");
    const sha = createHash("sha256").update(bytes).digest("hex");
    const mf = clone(b.manifest);
    mf.files.index = { name: `index.${sha.slice(0, 10)}.json`, bytes: bytes.length, sha256: sha };
    mf.counts.terms += 1;
    mf.counts.postings += 1;
    const files = { "manifest.json": enc(mf), [mf.files.docs.name]: b.files[mf.files.docs.name]!, [mf.files.index.name]: bytes, [mf.files.notices.name]: b.files[mf.files.notices.name]!, [mf.files.evidence.name]: b.files[mf.files.evidence.name]! };
    expect(verifyArtifact(files)).toContain("index_not_derived_from_shipped_text");
  });
});

describe("loader fails closed", () => {
  it("loads and searches the good artifact", async () => {
    const core = await loadWith(buildSynthetic().files);
    expect(core.search({ query: "widget" }).hits[0]?.title.map((s) => s.text).join("")).toBe("Widgets › Overview");
  });
  it("missing file -> missing", async () => {
    const { files, manifest } = buildSynthetic();
    const { [manifest.files.index.name]: _drop, ...rest } = files;
    expect((await failure(rest)).code).toBe("missing");
  });
  it("missing manifest -> missing", async () => {
    const { files } = buildSynthetic();
    const { "manifest.json": _m, ...rest } = files;
    expect((await failure(rest)).code).toBe("missing");
  });
  it("network error -> missing", async () => {
    const core = new EngineCore();
    await expect(core.load(BASE, async () => { throw new Error("offline"); })).rejects.toMatchObject({ code: "missing" });
  });
  it.each(["docs", "index", "notices", "evidence"] as const)("a flipped byte in %s -> corrupt (integrity)", async (which) => {
    const { files, manifest } = buildSynthetic();
    const name = manifest.files[which].name;
    const bad = files[name]!.slice();
    bad[Math.floor(bad.length / 2)] = (bad[Math.floor(bad.length / 2)]! + 1) % 256;
    const e = await failure({ ...files, [name]: bad });
    expect(e.code).toBe("corrupt");
    expect(e.message).toMatch(/integrity/);
  });
  it("a truncated file -> corrupt (size)", async () => {
    const { files, manifest } = buildSynthetic();
    const name = manifest.files.docs.name;
    expect((await failure({ ...files, [name]: files[name]!.slice(0, 50) })).message).toMatch(/size/);
  });
  it("a malformed manifest -> corrupt; an unknown schema -> unsupported", async () => {
    const { files, manifest } = buildSynthetic();
    expect((await failure({ ...files, "manifest.json": enc({ nope: 1 }) })).code).toBe("unsupported");
    expect((await failure({ ...files, "manifest.json": new TextEncoder().encode("not json") })).code).toBe("corrupt");
    const bad = clone(manifest) as unknown as Record<string, unknown>;
    bad.version = "x";
    expect((await failure({ ...files, "manifest.json": enc(bad) })).code).toBe("corrupt");
  });
  it("without WebCrypto the integrity check cannot run, so nothing loads", async () => {
    const { files } = buildSynthetic();
    vi.stubGlobal("crypto", undefined);
    const core = new EngineCore();
    await expect(core.load(BASE, memoryFetch(files))).rejects.toMatchObject({ code: "integrity_unavailable" });
    expect(core.loaded).toBe(false);
  });
  it("a failed reload leaves the engine unloaded (no stale data)", async () => {
    const good = buildSynthetic().files;
    const core = await loadWith(good);
    await expect(core.load(BASE, memoryFetch({}))).rejects.toBeInstanceOf(ArtifactError);
    expect(core.loaded).toBe(false);
    expect(() => core.search({ query: "widget" })).toThrow();
  });
});

describe("validators", () => {
  const m = () => validateManifest(clone(buildSynthetic().manifest));
  const docs = () => clone(dec(buildSynthetic().files[buildSynthetic().manifest.files.docs.name]!));
  it("accept the good artifact", () => {
    const b = buildSynthetic();
    expect(() => validateManifest(b.manifest)).not.toThrow();
    expect(() => validateDocs(docs(), m())).not.toThrow();
    expect(() => validateEvidence(SYNTH_EVIDENCE)).not.toThrow();
  });
  it.each([
    ["javascript: URL", (d: any) => { d.sections[0].url = "javascript:alert(1)"; }],
    ["http URL", (d: any) => { d.sections[0].url = d.sections[0].url.replace("https", "http"); }],
    ["other host", (d: any) => { d.sections[0].url = d.sections[0].url.replace("github.com", "evil.example"); }],
    ["link to another repo's file", (d: any) => { d.sections[0].url = d.sections[3].url; }],
    ["wrong commit", (d: any) => { d.sections[0].url = d.sections[0].url.replace("1".repeat(40), "9".repeat(40)); }],
    ["duplicate section id", (d: any) => { d.sections[1].sid = d.sections[0].sid; }],
    ["document index out of range", (d: any) => { d.sections[0].doc = 99; }],
    ["control character in text", (d: any) => { d.sections[0].content = "bad‮text"; }],
    ["over-long section", (d: any) => { d.sections[0].content = "x".repeat(1801); }],
    ["empty section", (d: any) => { d.sections[0].content = "   "; }],
    ["unknown repo", (d: any) => { d.documents[0].repo = "evil/repo"; }],
    ["count mismatch", (d: any) => { d.sections.pop(); }],
  ])("validateDocs rejects: %s", (_name, mutate) => {
    const d = docs();
    mutate(d);
    expect(() => validateDocs(d, m())).toThrow(ArtifactError);
  });
  it.each([
    ["posting past the last section", (ix: any) => { ix.terms.widget = [99, 1, 0]; }],
    ["unsorted postings", (ix: any) => { ix.terms.widget = [2, 1, 0, 1, 1, 0]; }],
    ["not a multiple of three", (ix: any) => { ix.terms.widget = [0, 1]; }],
    ["zero-frequency posting", (ix: any) => { ix.terms.widget = [0, 0, 0]; }],
    ["negative length", (ix: any) => { ix.len_body[0] = -1; }],
    ["length count mismatch", (ix: any) => { ix.len_body.pop(); }],
  ])("validateIndex rejects: %s", (_name, mutate) => {
    const b = buildSynthetic();
    const ix = clone(dec(b.files[b.manifest.files.index.name]!));
    mutate(ix);
    expect(() => validateIndex(ix, validateManifest(b.manifest))).toThrow(ArtifactError);
  });
  it("evidence must carry every number the Evidence page reads", () => {
    const bad = clone(SYNTH_EVIDENCE) as any;
    delete bad.browser_engine["ndcg@10"];
    expect(() => validateEvidence(bad)).toThrow(ArtifactError);
    const nan = clone(SYNTH_EVIDENCE) as any;
    nan.frozen_evaluation.dev.arms.bm25["ndcg@10"] = "0.5";
    expect(() => validateEvidence(nan)).toThrow(ArtifactError);
  });
});

describe("serving semantics over the synthetic artifact", () => {
  it("filters by source and by area without changing scores", async () => {
    const core = await loadWith(buildSynthetic().files);
    const all = core.search({ query: "widget gadget", limit: 50 });
    const beta = core.search({ query: "widget gadget", repos: ["beta/site"], limit: 50 });
    expect(beta.hits.every((h) => h.repo === "beta/site")).toBe(true);
    for (const h of beta.hits) expect(all.hits.find((x) => x.sid === h.sid)?.score).toBe(h.score);
    const area = core.search({ query: "widget", areas: ["alpha/docs/advanced"], limit: 50 });
    expect(area.hits.every((h) => h.area === "advanced")).toBe(true);
    expect(core.search({ query: "widget", repos: ["nope/none"] }).total).toBe(0);
  });
  it("returns hostile document text as data, and caps the query length and page size", async () => {
    const core = await loadWith(buildSynthetic().files);
    const r = core.search({ query: "palette", limit: 9999 });
    const text = r.hits[0]!.snippet.segments.map((s) => s.text).join("");
    expect(text).toContain("<script>alert(1)</script>");
    expect(r.hits.length).toBeLessThanOrEqual(50);
    expect(() => core.search({ query: "x".repeat(100_000) })).not.toThrow();
  });
  it("explain() equals the search score and rejects an unknown section", async () => {
    const core = await loadWith(buildSynthetic().files);
    const hit = core.search({ query: "widget colour" }).hits[0]!;
    expect(core.explain(hit.sid, "widget colour").score).toBeCloseTo(hit.score, 12);
    expect(() => core.explain("ffffffffffff", "widget")).toThrow(ArtifactError);
  });
});
