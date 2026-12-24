/** The engine's runtime core: download, verify, validate, index, search, explain.
 *
 * Runs inside a Web Worker in the app and in-process in tests (the same code either way).
 * Fails closed: any missing, truncated, mismatched or malformed file is an `ArtifactError` and
 * the engine stays unloaded. There is no fallback data.
 */
import {
  ArtifactError, type DocsJson, type Evidence, type Manifest, type SectionRow, sha256Hex, validateDocs, validateEvidence, validateIndex, validateManifest, MAX_FILE_BYTES,
} from "./artifact.ts";
import { type SearchIndex, explain as explainScore, search as runSearch, toSearchIndex } from "./bm25.ts";
import { type Segment, buildSnippet, highlight, type Snippet } from "./snippet.ts";

export type FetchLike = (url: string, init?: { cache?: "no-cache" | "default" }) => Promise<{ ok: boolean; status: number; arrayBuffer(): Promise<ArrayBuffer> }>;

export type LoadStage = "manifest" | "docs" | "index" | "notices" | "verify" | "build" | "ready";
export type Info = { manifest: Manifest; loadMs: number; evidence: Evidence };

export type SearchRequest = { query: string; repos?: string[]; areas?: string[]; limit?: number; offset?: number };
export type HitView = {
  sid: string;
  rank: number;
  score: number;
  matched: number;
  title: Segment[];
  snippet: Snippet;
  repo: string;
  area: string;
  page: string;
  path: string;
  anchor: string;
  blob: string;
  url: string;
};
export type SearchResponse = {
  terms: string[];
  known: string[];
  unknown: string[];
  total: number;
  hits: HitView[];
  ms: number;
};
export type ExplainResponse = ReturnType<typeof explainScore> & { sid: string };

const dec = new TextDecoder("utf-8", { fatal: true });

async function getBytes(fetchFn: FetchLike, url: string, expected?: { bytes: number; sha256: string }, noCache = false): Promise<Uint8Array> {
  let res;
  try {
    res = await fetchFn(url, noCache ? { cache: "no-cache" } : undefined);
  } catch {
    throw new ArtifactError("missing", "network error while downloading the snapshot");
  }
  if (!res.ok) throw new ArtifactError("missing", `snapshot file unavailable (${res.status})`);
  const buf = new Uint8Array(await res.arrayBuffer());
  if (buf.length > MAX_FILE_BYTES) throw new ArtifactError("corrupt", "snapshot file too large");
  if (expected) {
    if (buf.length !== expected.bytes) throw new ArtifactError("corrupt", "snapshot file has the wrong size");
    if ((await sha256Hex(buf)) !== expected.sha256) throw new ArtifactError("corrupt", "snapshot file failed its integrity check");
  }
  return buf;
}

function parse(bytes: Uint8Array): unknown {
  try {
    return JSON.parse(dec.decode(bytes));
  } catch {
    throw new ArtifactError("corrupt", "snapshot file is not valid JSON");
  }
}

export class EngineCore {
  private manifest: Manifest | null = null;
  private docs: DocsJson | null = null;
  private ix: SearchIndex | null = null;
  private bySid = new Map<string, number>();
  private loadMs = 0;
  notices = "";

  get loaded(): boolean {
    return this.ix !== null;
  }

  async load(baseUrl: string, fetchFn: FetchLike, onStage?: (s: LoadStage) => void): Promise<Info> {
    const t0 = performance.now();
    this.manifest = null; this.docs = null; this.ix = null; this.bySid.clear();
    const base = baseUrl.endsWith("/") ? baseUrl : `${baseUrl}/`;
    onStage?.("manifest");
    const manifest = validateManifest(parse(await getBytes(fetchFn, `${base}manifest.json`, undefined, true)));
    onStage?.("docs");
    const docsBytes = getBytes(fetchFn, `${base}${manifest.files.docs.name}`, manifest.files.docs);
    const indexBytes = getBytes(fetchFn, `${base}${manifest.files.index.name}`, manifest.files.index);
    const noticeBytes = getBytes(fetchFn, `${base}${manifest.files.notices.name}`, manifest.files.notices);
    const evidenceBytes = getBytes(fetchFn, `${base}${manifest.files.evidence.name}`, manifest.files.evidence);
    const [d, i, n, ev] = await Promise.all([docsBytes, indexBytes, noticeBytes, evidenceBytes]);
    onStage?.("verify");
    const docs = validateDocs(parse(d), manifest);
    const indexJson = validateIndex(parse(i), manifest);
    const evidence = validateEvidence(parse(ev));
    onStage?.("build");
    const ix = toSearchIndex(indexJson);
    const bySid = new Map<string, number>();
    docs.sections.forEach((s, k) => bySid.set(s.sid, k));
    this.manifest = manifest; this.docs = docs; this.ix = ix; this.bySid = bySid;
    this.notices = dec.decode(n);
    this.loadMs = performance.now() - t0;
    onStage?.("ready");
    return { manifest, loadMs: this.loadMs, evidence };
  }

  private need(): { m: Manifest; docs: DocsJson; ix: SearchIndex } {
    if (!this.manifest || !this.docs || !this.ix) throw new ArtifactError("missing", "snapshot not loaded");
    return { m: this.manifest, docs: this.docs, ix: this.ix };
  }

  search(req: SearchRequest): SearchResponse {
    const { docs, ix } = this.need();
    const t0 = performance.now();
    const repos = req.repos?.length ? new Set(req.repos) : null;
    const areas = req.areas?.length ? new Set(req.areas) : null;
    const filter = repos || areas
      ? (d: number) => {
          const doc = docs.documents[(docs.sections[d] as SectionRow).doc];
          return !!doc && (!repos || repos.has(doc.repo)) && (!areas || areas.has(`${doc.repo}/${doc.area}`));
        }
      : undefined;
    const limit = Math.min(Math.max(req.limit ?? 10, 1), 50);
    const offset = Math.max(req.offset ?? 0, 0);
    const out = runSearch(ix, req.query.slice(0, 500), { filter, limit, offset });
    const terms = new Set(out.terms);
    const hits: HitView[] = out.hits.map((h, k) => {
      const s = docs.sections[h.doc] as SectionRow;
      const doc = docs.documents[s.doc]!;
      return {
        sid: s.sid, rank: offset + k + 1, score: h.score, matched: h.matched,
        title: highlight(s.title, terms), snippet: buildSnippet(s.content, terms),
        repo: doc.repo, area: doc.area, page: doc.page, path: doc.path, anchor: s.anchor, blob: doc.blob, url: s.url,
      };
    });
    return { terms: out.terms, known: out.known, unknown: out.unknown, total: out.total, hits, ms: performance.now() - t0 };
  }

  explain(sid: string, query: string): ExplainResponse {
    const { ix } = this.need();
    const doc = this.bySid.get(sid);
    if (doc === undefined) throw new ArtifactError("corrupt", "unknown section");
    return { sid, ...explainScore(ix, query.slice(0, 500), doc) };
  }
}
