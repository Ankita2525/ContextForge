// Rank evaluation queries with the SAME engine the browser runs, over a built artifact.
//   node scripts/rank-queries.mjs --data <artifact dir> --queries <queries.jsonl> --split dev --out <rankings.jsonl>
// Sections are collapsed to documents (best section first), like the Python evaluation harness.
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { performance } from "node:perf_hooks";
import { search, toSearchIndex } from "../src/engine/bm25.ts";

const arg = (n) => process.argv[process.argv.indexOf(`--${n}`) + 1];
const dir = resolve(arg("data"));
const split = arg("split");
const manifest = JSON.parse(readFileSync(resolve(dir, "manifest.json"), "utf8"));
const docs = JSON.parse(readFileSync(resolve(dir, manifest.files.docs.name), "utf8"));
const ix = toSearchIndex(JSON.parse(readFileSync(resolve(dir, manifest.files.index.name), "utf8")));
const queries = readFileSync(resolve(arg("queries")), "utf8").trim().split("\n").map((l) => JSON.parse(l)).filter((q) => q.split === split);

const out = [];
for (const q of queries) {
  const t0 = performance.now();
  const r = search(ix, q.text, { limit: ix.n });
  const ms = performance.now() - t0;
  const ranked = [];
  const seen = new Set();
  for (const h of r.hits) {
    const d = docs.documents[docs.sections[h.doc].doc];
    const id = `doc:${d.repo}:${d.path}`;
    if (!seen.has(id)) {
      seen.add(id);
      ranked.push(id);
    }
  }
  out.push({ query_id: q.id, ranked: ranked.slice(0, 50), total_sections: r.total, top_score: r.hits[0]?.score ?? null, ms: Number(ms.toFixed(3)) });
}
writeFileSync(resolve(arg("out")), out.map((o) => JSON.stringify(o)).join("\n") + "\n");
process.stdout.write(JSON.stringify({ split, queries: out.length, version: manifest.version }) + "\n");
