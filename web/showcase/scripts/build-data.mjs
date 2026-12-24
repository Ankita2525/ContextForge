// Build the distributable snapshot data from the Python publication export.
//   node scripts/build-data.mjs --records <records.json> --notices <NOTICES.txt> --evidence <evidence.json> --out <dir> [--built-at ISO]
// Re-reads what it wrote and runs the independent artifact review; exits non-zero on any problem.
import { mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { resolve } from "node:path";
import { buildArtifact, verifyArtifact } from "../src/builder/build.ts";

const arg = (name) => {
  const i = process.argv.indexOf(`--${name}`);
  return i > 0 ? process.argv[i + 1] : undefined;
};
const records = arg("records");
const notices = arg("notices");
const evidencePath = arg("evidence");
const out = arg("out");
if (!records || !notices || !evidencePath || !out) {
  process.stderr.write("usage: build-data.mjs --records <records.json> --notices <NOTICES.txt> --evidence <evidence.json> --out <dir> [--built-at ISO]\n");
  process.exit(2);
}
const builtAt = arg("built-at") ?? new Date().toISOString().replace(/\.\d+Z$/, "Z");
const exp = JSON.parse(readFileSync(resolve(records), "utf8"));
const evidence = JSON.parse(readFileSync(resolve(evidencePath), "utf8"));
const built = buildArtifact(exp, readFileSync(resolve(notices), "utf8"), evidence, builtAt);

const dir = resolve(out);
rmSync(dir, { recursive: true, force: true });
mkdirSync(dir, { recursive: true });
for (const [name, bytes] of Object.entries(built.files)) writeFileSync(resolve(dir, name), bytes);

const onDisk = Object.fromEntries(readdirSync(dir).map((n) => [n, new Uint8Array(readFileSync(resolve(dir, n)))]));
const problems = verifyArtifact(onDisk, exp);
const sizes = Object.fromEntries(Object.entries(onDisk).map(([n, b]) => [n, { bytes: b.length, gzip_bytes: gzipSync(b).length }]));
const summary = { version: built.manifest.version, counts: built.manifest.counts, built_at: builtAt, sizes, problems };
process.stdout.write(JSON.stringify(summary, null, 2) + "\n");
process.exit(problems.length ? 1 : 0);
