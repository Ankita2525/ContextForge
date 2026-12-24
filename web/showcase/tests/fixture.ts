// SYNTHETIC fixture for component and artifact tests: invented sections about "widgets", never
// real documentation. Built with the production builder so the validators see a genuine artifact.
import { buildArtifact, verifyArtifact } from "../src/builder/build.ts";

const FP = "ab".repeat(32);
const COMMIT_A = "1".repeat(40);
const COMMIT_B = "2".repeat(40);

export const SYNTH_EXPORT = {
  schema: "contextforge.publication.export/1",
  policy_version: 1,
  fingerprint_sha256: FP,
  sources: [
    { repo: "alpha/docs", site_name: "Alpha documentation", commit: COMMIT_A, commit_time: "2026-01-01T00:00:00+00:00", fetched_at: "2026-01-02T00:00:00+00:00", license_spdx: "MIT", license_url: `https://github.com/alpha/docs/blob/${COMMIT_A}/LICENSE`, attribution: "Synthetic attribution A.", repo_url: "https://github.com/alpha/docs", notice_blob_sha: null, license_blob_sha: "3".repeat(40) },
    { repo: "beta/site", site_name: "Beta documentation", commit: COMMIT_B, commit_time: "2026-01-03T00:00:00+00:00", fetched_at: "2026-01-04T00:00:00+00:00", license_spdx: "Apache-2.0", license_url: `https://github.com/beta/site/blob/${COMMIT_B}/LICENSE`, attribution: "Synthetic attribution B.", repo_url: "https://github.com/beta/site", notice_blob_sha: null, license_blob_sha: "4".repeat(40) },
  ],
  documents: [
    { repo: "alpha/docs", path: "docs/tutorial/widgets.md", blob_sha: "5".repeat(40), page_title: "Widgets", area: "tutorial", parent_id: "doc:alpha/docs:docs/tutorial/widgets.md" },
    { repo: "alpha/docs", path: "docs/advanced/colours.md", blob_sha: "6".repeat(40), page_title: "Colours", area: "advanced", parent_id: "doc:alpha/docs:docs/advanced/colours.md" },
    { repo: "beta/site", path: "_guide/gadgets.md", blob_sha: "7".repeat(40), page_title: "Gadgets", area: "guide", parent_id: "doc:beta/site:_guide/gadgets.md" },
  ],
  sections: [
    { sid: "aaaaaaaaaaa1", doc: 0, anchor: "overview", title: "Widgets › Overview", content: "Widgets are small gadgets. A widget has a name and a colour. Use the widget_factory to build one.", source_url: `https://github.com/alpha/docs/blob/${COMMIT_A}/docs/tutorial/widgets.md` },
    { sid: "aaaaaaaaaaa2", doc: 0, anchor: "errors", title: "Widgets › Errors", content: "A timeout error means the widget did not answer in time. Retry the request.", source_url: `https://github.com/alpha/docs/blob/${COMMIT_A}/docs/tutorial/widgets.md` },
    { sid: "aaaaaaaaaaa3", doc: 1, anchor: "palette", title: "Colours › Palette", content: "The palette lists every colour. Colour names are lower case. <b>not markup</b> & <script>alert(1)</script>", source_url: `https://github.com/alpha/docs/blob/${COMMIT_A}/docs/advanced/colours.md` },
    { sid: "bbbbbbbbbbb1", doc: 2, anchor: "devices", title: "Gadgets › Devices", content: "Gadgets are devices. Widgets can be attached to a gadget. The constructor builds the gadget.", source_url: `https://github.com/beta/site/blob/${COMMIT_B}/_guide/gadgets.md` },
  ],
};

export const SYNTH_EVIDENCE = {
  schema: "contextforge.evidence/1",
  sources: { "synthetic/source.json": "0".repeat(64) },
  browser_engine: { split: "dev", answerable_queries: 5, "ndcg@10": 0.5, "recall@10": 0.6, "mrr@10": 0.7, "judged@10": 0.8, "opensearch_bm25_ndcg@10": 0.4, delta_vs_opensearch_bm25: 0.1, ci95: [-0.1, 0.3], ci_excludes_zero: false },
  frozen_evaluation: {
    dev: { split: "dev", answerable_queries: 5, arms: { bm25: { "ndcg@10": 0.4, "recall@10": 0.5, "mrr@10": 0.6 }, vector: { "ndcg@10": 0.3, "recall@10": 0.4, "mrr@10": 0.5 }, hybrid: { "ndcg@10": 0.5, "recall@10": 0.6, "mrr@10": 0.7 } }, "hybrid_vs_bm25_ndcg@10": { delta: 0.1, ci95: [0.01, 0.2], ci_excludes_zero: true } },
    heldout: { split: "heldout", answerable_queries: 4, arms: { bm25: { "ndcg@10": 0.41, "recall@10": 0.51, "mrr@10": 0.61 }, vector: { "ndcg@10": 0.31, "recall@10": 0.41, "mrr@10": 0.51 }, hybrid: { "ndcg@10": 0.45, "recall@10": 0.55, "mrr@10": 0.65 } }, "hybrid_vs_bm25_ndcg@10": { delta: 0.04, ci95: [-0.1, 0.2], ci_excludes_zero: false } },
  },
  distributed_experiments: {
    environment: "Synthetic test machine",
    load: {
      single_node: { label: "s", slo_passed: "1/1", hybrid_c16: { requests: 10, goodput_rps: 5, p95_ms: 100, failures: 0 }, bm25_c16: { requests: 20, goodput_rps: 9, p95_ms: 50, failures: 0 }, overload_c32_refused_pct: { bm25: 60, vector: 61, hybrid: 62, context: 63 }, nodes: 1 },
      three_node: { label: "c", slo_passed: "1/1", hybrid_c16: { requests: 10, goodput_rps: 4, p95_ms: 120, failures: 0 }, bm25_c16: { requests: 20, goodput_rps: 8, p95_ms: 60, failures: 0 }, overload_c32_refused_pct: { bm25: 64, vector: 65, hybrid: 66, context: 67 }, nodes: 3 },
    },
    faults: {
      primary_node_sigkill: { successes: 10, requests: 10, longest_success_gap_s: 0.4, green_after_restart_s: 9 },
      primary_node_graceful_stop: { successes: 10, requests: 10, longest_success_gap_s: 0.3, green_after_restart_s: 8 },
      authority_outage_10s: { requests: 20, failed: 5, failure_classes: { "503": 5 }, served_during_outage: 0 },
    },
  },
};

export const SYNTH_NOTICES = "Synthetic notices\nMIT License\nApache License\nmodified excerpts\n";

export function buildSynthetic() {
  const built = buildArtifact(SYNTH_EXPORT, SYNTH_NOTICES, SYNTH_EVIDENCE, "2026-02-01T00:00:00Z");
  return { ...built, problems: verifyArtifact(built.files, SYNTH_EXPORT) };
}

/** A fetch() over an in-memory artifact (no network). `mutate` can break or remove files. */
export function memoryFetch(files: Record<string, Uint8Array>, base = "https://static.test/app/data/") {
  return async (url: string) => {
    const name = url.startsWith(base) ? url.slice(base.length) : "";
    const bytes = files[name];
    if (!bytes) return { ok: false, status: 404, arrayBuffer: async () => new ArrayBuffer(0) };
    const copy = bytes.slice();
    return { ok: true, status: 200, arrayBuffer: async () => copy.buffer as ArrayBuffer };
  };
}
export const BASE = "https://static.test/app/data/";
