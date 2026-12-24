/** Builds and verifies the distributable snapshot from the Python publication export.
 * Used by `scripts/build-data.mjs` and by tests; never imported by the browser app. */
import { createHash } from "node:crypto";
import { type DocRow, type Manifest, type SectionRow, SCHEMA, validateDocs, validateEvidence, validateIndex, validateManifest } from "../engine/artifact.ts";
import { ANALYZER_VERSION } from "../engine/analyzer.ts";
import { DEFAULT_PARAMS, buildIndexJson } from "../engine/bm25.ts";

export const EXPORT_SCHEMA = "contextforge.publication.export/1";

type ExportJson = {
  schema: string;
  policy_version: number;
  fingerprint_sha256: string;
  sources: Array<Record<string, string | null>>;
  documents: Array<{ repo: string; path: string; blob_sha: string; page_title: string; area: string; parent_id: string }>;
  sections: Array<{ sid: string; doc: number; anchor: string; title: string; content: string; source_url: string }>;
};

const sha = (b: Uint8Array | string) => createHash("sha256").update(b).digest("hex");
const enc = (s: string) => new TextEncoder().encode(s);
const json = (o: unknown) => enc(JSON.stringify(o));

export type Built = { manifest: Manifest; files: Record<string, Uint8Array> };

export function buildArtifact(exp: ExportJson, notices: string, evidence: unknown, builtAt: string): Built {
  if (exp.schema !== EXPORT_SCHEMA) throw new Error("unsupported export schema");
  const documents: DocRow[] = exp.documents.map((d) => ({ repo: d.repo, path: d.path, blob: d.blob_sha, page: d.page_title, area: d.area }));
  const sections: SectionRow[] = exp.sections.map((s) => ({ sid: s.sid, doc: s.doc, anchor: s.anchor, title: s.title, content: s.content, url: s.source_url }));
  const index = buildIndexJson(sections);
  const docsBytes = json({ documents, sections });
  const indexBytes = json(index);
  const noticeBytes = enc(notices);
  const evidenceBytes = json(validateEvidence(evidence));
  const name = (stem: string, ext: string, b: Uint8Array) => `${stem}.${sha(b).slice(0, 10)}.${ext}`;
  const files = {
    docs: { name: name("docs", "json", docsBytes), bytes: docsBytes.length, sha256: sha(docsBytes) },
    index: { name: name("index", "json", indexBytes), bytes: indexBytes.length, sha256: sha(indexBytes) },
    notices: { name: name("NOTICES", "txt", noticeBytes), bytes: noticeBytes.length, sha256: sha(noticeBytes) },
    evidence: { name: name("evidence", "json", evidenceBytes), bytes: evidenceBytes.length, sha256: sha(evidenceBytes) },
  };
  const areaCount = new Map<string, number>();
  for (const s of sections) {
    const d = documents[s.doc] as DocRow;
    const k = `${d.repo}\u0000${d.area}`;
    areaCount.set(k, (areaCount.get(k) ?? 0) + 1);
  }
  const areas = [...areaCount].sort(([a], [b]) => (a < b ? -1 : 1)).map(([k, sections]) => {
    const [repo, area] = k.split("\u0000") as [string, string];
    return { repo, area, sections };
  });
  const manifest: Manifest = {
    schema: SCHEMA,
    version: `snapshot-v1-${exp.fingerprint_sha256.slice(0, 12)}`,
    fingerprint_sha256: exp.fingerprint_sha256,
    policy_version: exp.policy_version,
    analyzer_version: ANALYZER_VERSION,
    bm25: { ...DEFAULT_PARAMS },
    built_at: builtAt,
    sources: exp.sources.map((s) => ({
      repo: s.repo as string, site_name: s.site_name as string, commit: s.commit as string,
      commit_time: s.commit_time as string, fetched_at: s.fetched_at as string,
      license_spdx: s.license_spdx as string, license_url: s.license_url as string,
      attribution: s.attribution as string, repo_url: s.repo_url as string,
    })),
    counts: {
      sections: sections.length,
      documents: documents.length,
      terms: Object.keys(index.terms).length,
      postings: Object.values(index.terms).reduce((n, l) => n + l.length / 3, 0),
    },
    areas,
    files,
  };
  return {
    manifest,
    files: {
      "manifest.json": json(manifest),
      [files.docs.name]: docsBytes,
      [files.index.name]: indexBytes,
      [files.notices.name]: noticeBytes,
      [files.evidence.name]: evidenceBytes,
    },
  };
}

/** Independent review of a built artifact. Returns problem codes ([] == the artifact is sound). */
export function verifyArtifact(files: Record<string, Uint8Array>, records?: ExportJson): string[] {
  const problems: string[] = [];
  const dec = (b: Uint8Array) => new TextDecoder("utf-8", { fatal: true }).decode(b);
  let manifest: Manifest;
  try {
    manifest = validateManifest(JSON.parse(dec(files["manifest.json"] as Uint8Array)));
  } catch {
    return ["manifest"];
  }
  const expectedNames = new Set(["manifest.json", manifest.files.docs.name, manifest.files.index.name, manifest.files.notices.name, manifest.files.evidence.name]);
  if (Object.keys(files).some((n) => !expectedNames.has(n))) problems.push("unexpected_file");
  for (const f of [manifest.files.docs, manifest.files.index, manifest.files.notices, manifest.files.evidence]) {
    const b = files[f.name];
    if (!b || b.length !== f.bytes || sha(b) !== f.sha256) problems.push(`integrity:${f.name}`);
  }
  if (problems.length) return problems;
  try {
    const docs = validateDocs(JSON.parse(dec(files[manifest.files.docs.name] as Uint8Array)), manifest);
    const shipped = validateIndex(JSON.parse(dec(files[manifest.files.index.name] as Uint8Array)), manifest);
    // The index may contain nothing but terms derived from the shipped text.
    const rebuilt = JSON.stringify(buildIndexJson(docs.sections));
    if (JSON.stringify(shipped) !== rebuilt) problems.push("index_not_derived_from_shipped_text");
    validateEvidence(JSON.parse(dec(files[manifest.files.evidence.name] as Uint8Array)));
    const notices = dec(files[manifest.files.notices.name] as Uint8Array);
    if (!/MIT License/.test(notices) || !/Apache License/.test(notices) || !/modified excerpts/.test(notices)) problems.push("notices_incomplete");
    if (records) {
      if (records.fingerprint_sha256 !== manifest.fingerprint_sha256) problems.push("fingerprint");
      if (records.sections.length !== docs.sections.length) problems.push("section_count");
      else {
        records.sections.forEach((r, i) => {
          const s = docs.sections[i] as SectionRow;
          if (r.sid !== s.sid || r.title !== s.title || r.content !== s.content || r.source_url !== s.url) problems.push(`section_differs:${i}`);
        });
      }
    }
  } catch (e) {
    problems.push(`invalid:${e instanceof Error ? e.message : "unknown"}`);
  }
  return [...new Set(problems)];
}
