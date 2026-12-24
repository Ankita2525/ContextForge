/** The distributable snapshot: schema, strict validation and integrity checks.
 *
 * Everything the browser downloads is validated before it is used, and a failure is an error
 * state, never a silent fallback to other data. Browser assets are PUBLIC: the artifact holds
 * only the sections approved by the publication policy, their provenance, and a derived index.
 */
import type { Bm25Params } from "./bm25.ts";
import type { IndexJson } from "./bm25.ts";

export const SCHEMA = "contextforge.snapshot/1";
export const MAX_FILE_BYTES = 16 * 1024 * 1024;
export const MAX_SECTION_CHARS = 1800;

export type ErrorCode = "missing" | "corrupt" | "integrity_unavailable" | "unsupported";
export class ArtifactError extends Error {
  readonly code: ErrorCode;
  constructor(code: ErrorCode, message: string) {
    super(message);
    this.name = "ArtifactError";
    this.code = code;
  }
}

export type SourceInfo = {
  repo: string;
  site_name: string;
  commit: string;
  commit_time: string;
  fetched_at: string;
  license_spdx: string;
  license_url: string;
  attribution: string;
  repo_url: string;
};
export type FileInfo = { name: string; bytes: number; sha256: string };
export type Manifest = {
  schema: typeof SCHEMA;
  version: string;
  fingerprint_sha256: string;
  policy_version: number;
  analyzer_version: number;
  bm25: Bm25Params;
  built_at: string;
  sources: SourceInfo[];
  counts: { sections: number; documents: number; terms: number; postings: number };
  areas: Array<{ repo: string; area: string; sections: number }>;
  files: { docs: FileInfo; index: FileInfo; notices: FileInfo; evidence: FileInfo };
};
export type DocRow = { repo: string; path: string; blob: string; page: string; area: string };
export type SectionRow = { sid: string; doc: number; anchor: string; title: string; content: string; url: string };
export type DocsJson = { documents: DocRow[]; sections: SectionRow[] };

const bad = (msg: string): never => {
  throw new ArtifactError("corrupt", msg);
};
const isObj = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);
const str = (o: Record<string, unknown>, k: string, max = 2000): string => {
  const v = o[k];
  if (typeof v !== "string" || v.length > max) return bad(`field ${k}`);
  return v;
};
const int = (o: Record<string, unknown>, k: string, max = 1e9): number => {
  const v = o[k];
  if (typeof v !== "number" || !Number.isInteger(v) || v < 0 || v > max) return bad(`field ${k}`);
  return v;
};

const HEX64 = /^[0-9a-f]{64}$/;
const HEX40 = /^[0-9a-f]{40}$/;
const CONTROL = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f​-‏‪-‮⁦-⁩﻿]/;
export const SOURCE_URL = /^https:\/\/github\.com\/([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)\/blob\/([0-9a-f]{40})\/([A-Za-z0-9_./-]+)$/;
const LINK = /^https:\/\/github\.com\/[A-Za-z0-9_.\-/]+$/;
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/;

function fileInfo(x: unknown, name: string): FileInfo {
  if (!isObj(x)) return bad(`files.${name}`);
  const f = { name: str(x, "name", 100), bytes: int(x, "bytes", MAX_FILE_BYTES), sha256: str(x, "sha256", 64) };
  if (!HEX64.test(f.sha256) || !/^[A-Za-z0-9._-]+$/.test(f.name)) return bad(`files.${name}`);
  return f;
}

export function validateManifest(x: unknown): Manifest {
  if (!isObj(x)) return bad("manifest");
  if (x.schema !== SCHEMA) throw new ArtifactError("unsupported", "unsupported snapshot schema");
  const version = str(x, "version", 80);
  const fingerprint = str(x, "fingerprint_sha256", 64);
  const builtAt = str(x, "built_at", 40);
  if (!HEX64.test(fingerprint) || !ISO.test(builtAt) || !/^snapshot-v\d+-[0-9a-f]{12}$/.test(version)) return bad("manifest identity");
  const bm = x.bm25;
  if (!isObj(bm)) return bad("bm25");
  const params = {} as Record<string, number>;
  for (const k of ["k1", "bTitle", "bBody", "wTitle", "wBody"]) {
    const v = bm[k];
    if (typeof v !== "number" || !Number.isFinite(v) || v < 0 || v > 10) return bad("bm25");
    params[k] = v;
  }
  if (!Array.isArray(x.sources) || x.sources.length < 1 || x.sources.length > 8) return bad("sources");
  const sources = x.sources.map((s: unknown): SourceInfo => {
    if (!isObj(s)) return bad("source");
    const o = {
      repo: str(s, "repo", 100), site_name: str(s, "site_name", 100), commit: str(s, "commit", 40),
      commit_time: str(s, "commit_time", 40), fetched_at: str(s, "fetched_at", 40), license_spdx: str(s, "license_spdx", 40),
      license_url: str(s, "license_url", 400), attribution: str(s, "attribution", 1000), repo_url: str(s, "repo_url", 200),
    };
    if (!HEX40.test(o.commit) || !ISO.test(o.commit_time) || !ISO.test(o.fetched_at) || !LINK.test(o.license_url) || !LINK.test(o.repo_url)) return bad("source");
    return o;
  });
  const c = x.counts;
  if (!isObj(c) || !Array.isArray(x.areas)) return bad("counts");
  const counts = { sections: int(c, "sections", 1e6), documents: int(c, "documents", 1e6), terms: int(c, "terms", 1e7), postings: int(c, "postings", 1e8) };
  const areas = x.areas.map((a: unknown) => {
    if (!isObj(a)) return bad("area");
    return { repo: str(a, "repo", 100), area: str(a, "area", 60), sections: int(a, "sections", 1e6) };
  });
  const files = x.files;
  if (!isObj(files)) return bad("files");
  return {
    schema: SCHEMA, version, fingerprint_sha256: fingerprint, policy_version: int(x, "policy_version", 1000),
    analyzer_version: int(x, "analyzer_version", 1000), bm25: params as unknown as Bm25Params, built_at: builtAt,
    sources, counts, areas,
    files: {
      docs: fileInfo(files.docs, "docs"), index: fileInfo(files.index, "index"),
      notices: fileInfo(files.notices, "notices"), evidence: fileInfo(files.evidence, "evidence"),
    },
  };
}

export function validateDocs(x: unknown, m: Manifest): DocsJson {
  if (!isObj(x) || !Array.isArray(x.documents) || !Array.isArray(x.sections)) return bad("docs");
  if (x.documents.length !== m.counts.documents || x.sections.length !== m.counts.sections) return bad("docs counts");
  const repos = new Map(m.sources.map((s) => [s.repo, s]));
  const documents = x.documents.map((d: unknown): DocRow => {
    if (!isObj(d)) return bad("document");
    const row = { repo: str(d, "repo", 100), path: str(d, "path", 300), blob: str(d, "blob", 40), page: str(d, "page", 300), area: str(d, "area", 60) };
    if (!repos.has(row.repo) || !HEX40.test(row.blob) || !/^[A-Za-z0-9_./-]+$/.test(row.path)) return bad("document");
    return row;
  });
  const seen = new Set<string>();
  const sections = x.sections.map((s: unknown): SectionRow => {
    if (!isObj(s)) return bad("section");
    const row = {
      sid: str(s, "sid", 12), doc: int(s, "doc", documents.length - 1), anchor: str(s, "anchor", 200),
      title: str(s, "title", 1000), content: str(s, "content", MAX_SECTION_CHARS), url: str(s, "url", 500),
    };
    const doc = documents[row.doc] as DocRow;
    const u = SOURCE_URL.exec(row.url);
    const src = repos.get(doc.repo) as SourceInfo;
    if (!/^[0-9a-f]{12}$/.test(row.sid) || seen.has(row.sid)) return bad("section id");
    seen.add(row.sid);
    // the link must point at the exact pinned file of the section's own document
    if (!u || u[1] !== doc.repo || u[2] !== src.commit || u[3] !== doc.path) return bad("section url");
    if (CONTROL.test(row.title) || CONTROL.test(row.content) || row.content.trim() === "") return bad("section text");
    return row;
  });
  return { documents, sections };
}

export function validateIndex(x: unknown, m: Manifest): IndexJson {
  if (!isObj(x) || !isObj(x.terms) || !Array.isArray(x.len_title) || !Array.isArray(x.len_body)) return bad("index");
  const n = m.counts.sections;
  if (x.n !== n || x.len_title.length !== n || x.len_body.length !== n) return bad("index counts");
  for (const arr of [x.len_title, x.len_body] as unknown[][]) for (const v of arr) if (!Number.isInteger(v) || (v as number) < 0 || (v as number) > 1e6) return bad("index lengths");
  let terms = 0;
  let postings = 0;
  for (const [t, list] of Object.entries(x.terms)) {
    if (t.length === 0 || t.length > 64 || !Array.isArray(list) || list.length === 0 || list.length % 3 !== 0) return bad("postings");
    let prev = -1;
    for (let i = 0; i < list.length; i += 3) {
      const d = list[i];
      const a = list[i + 1];
      const b = list[i + 2];
      if (!Number.isInteger(d) || d <= prev || d >= n || !Number.isInteger(a) || a < 0 || !Number.isInteger(b) || b < 0 || a + b === 0) return bad("postings");
      prev = d;
    }
    terms++;
    postings += list.length / 3;
  }
  if (terms !== m.counts.terms || postings !== m.counts.postings) return bad("index counts");
  return x as unknown as IndexJson;
}

export async function sha256Hex(bytes: ArrayBuffer | Uint8Array): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) throw new ArtifactError("integrity_unavailable", "This browser context cannot verify file integrity (needs HTTPS or localhost).");
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  const digest = await subtle.digest("SHA-256", view as unknown as BufferSource);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// ---------------------------------------------------------------------------------- evidence
export type EvalArms = Record<"bm25" | "vector" | "hybrid", { "ndcg@10": number; "recall@10": number; "mrr@10": number }>;
export type EvalBlock = {
  split: string;
  answerable_queries: number;
  arms: EvalArms;
  "hybrid_vs_bm25_ndcg@10": { delta: number; ci95: [number, number]; ci_excludes_zero: boolean };
};
export type LoadCell = { requests: number; goodput_rps: number; p95_ms: number; failures: number };
export type LoadBlock = {
  label: string;
  slo_passed: string;
  hybrid_c16: LoadCell;
  bm25_c16: LoadCell;
  overload_c32_refused_pct: Record<"bm25" | "vector" | "hybrid" | "context", number>;
  nodes: number;
};
export type FaultRow = { successes: number; requests: number; longest_success_gap_s: number; green_after_restart_s: number };
export type Evidence = {
  schema: "contextforge.evidence/1";
  sources: Record<string, string>;
  browser_engine: {
    split: string; answerable_queries: number; "ndcg@10": number; "recall@10": number; "mrr@10": number; "judged@10": number;
    "opensearch_bm25_ndcg@10": number; delta_vs_opensearch_bm25: number; ci95: [number, number]; ci_excludes_zero: boolean;
  };
  frozen_evaluation: { dev: EvalBlock; heldout: EvalBlock };
  distributed_experiments: {
    environment: string;
    load: { single_node: LoadBlock; three_node: LoadBlock };
    faults: {
      primary_node_sigkill: FaultRow;
      primary_node_graceful_stop: FaultRow;
      authority_outage_10s: { requests: number; failed: number; failure_classes: Record<string, number>; served_during_outage: number };
    };
  };
};

function walk(x: unknown, depth = 0): void {
  if (depth > 7) bad("evidence depth");
  if (typeof x === "string") {
    if (x.length > 400) bad("evidence string");
  } else if (typeof x === "number") {
    if (!Number.isFinite(x)) bad("evidence number");
  } else if (Array.isArray(x)) {
    if (x.length > 100) bad("evidence array");
    x.forEach((v) => walk(v, depth + 1));
  } else if (isObj(x)) {
    const keys = Object.keys(x);
    if (keys.length > 100) bad("evidence object");
    keys.forEach((k) => walk(x[k], depth + 1));
  } else if (x !== null && typeof x !== "boolean") bad("evidence value");
}

function at(x: unknown, path: string, kind: "number" | "string" | "boolean"): void {
  let v: unknown = x;
  for (const k of path.split(".")) {
    if (!isObj(v) || !Object.hasOwn(v, k)) return bad(`evidence.${path}`);
    v = v[k];
  }
  if (typeof v !== kind) bad(`evidence.${path}`);
}

export function validateEvidence(x: unknown): Evidence {
  if (!isObj(x) || x.schema !== "contextforge.evidence/1") return bad("evidence schema");
  walk(x);
  for (const split of ["dev", "heldout"]) {
    for (const arm of ["bm25", "vector", "hybrid"]) {
      for (const m of ["ndcg@10", "recall@10", "mrr@10"]) at(x, `frozen_evaluation.${split}.arms.${arm}.${m}`, "number");
    }
    at(x, `frozen_evaluation.${split}.answerable_queries`, "number");
    at(x, `frozen_evaluation.${split}.hybrid_vs_bm25_ndcg@10.delta`, "number");
    at(x, `frozen_evaluation.${split}.hybrid_vs_bm25_ndcg@10.ci_excludes_zero`, "boolean");
  }
  for (const m of ["ndcg@10", "recall@10", "mrr@10", "judged@10", "opensearch_bm25_ndcg@10", "delta_vs_opensearch_bm25", "answerable_queries"]) at(x, `browser_engine.${m}`, "number");
  at(x, "browser_engine.ci_excludes_zero", "boolean");
  at(x, "distributed_experiments.environment", "string");
  for (const t of ["single_node", "three_node"]) {
    at(x, `distributed_experiments.load.${t}.slo_passed`, "string");
    at(x, `distributed_experiments.load.${t}.nodes`, "number");
    for (const c of ["hybrid_c16", "bm25_c16"]) for (const f of ["requests", "goodput_rps", "p95_ms", "failures"]) at(x, `distributed_experiments.load.${t}.${c}.${f}`, "number");
    for (const m of ["bm25", "vector", "hybrid", "context"]) at(x, `distributed_experiments.load.${t}.overload_c32_refused_pct.${m}`, "number");
  }
  for (const f of ["primary_node_sigkill", "primary_node_graceful_stop"]) for (const k of ["successes", "requests", "longest_success_gap_s", "green_after_restart_s"]) at(x, `distributed_experiments.faults.${f}.${k}`, "number");
  for (const k of ["requests", "failed", "served_during_outage"]) at(x, `distributed_experiments.faults.authority_outage_10s.${k}`, "number");
  return x as unknown as Evidence;
}
