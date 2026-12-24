// A deliberately dumb static file server for testing the production build the way static hosting
// serves it: a base path, gzip for text types, real 404s, no rewrites, no server logic, no
// secrets. `node scripts/serve.mjs --dir dist --base /contextforge/ --port 4173`
import { createReadStream, existsSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, normalize, resolve } from "node:path";
import { createGzip } from "node:zlib";

const arg = (n, d) => {
  const i = process.argv.indexOf(`--${n}`);
  return i > 0 ? process.argv[i + 1] : d;
};
const dir = resolve(arg("dir", "dist"));
const base = arg("base", "/");
const port = Number(arg("port", "4173"));
const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".svg": "image/svg+xml",
};
const server = createServer((req, res) => {
  const url = new URL(req.url ?? "/", "http://x");
  if (!url.pathname.startsWith(base)) {
    res.writeHead(404, { "content-type": "text/plain" }).end("not found");
    return;
  }
  let rel = decodeURIComponent(url.pathname.slice(base.length)) || "index.html";
  if (rel.endsWith("/")) rel += "index.html";
  const file = normalize(join(dir, rel));
  if (!file.startsWith(dir) || !existsSync(file) || !statSync(file).isFile()) {
    res.writeHead(404, { "content-type": "text/plain" }).end("not found");
    return;
  }
  const type = TYPES[extname(file)] ?? "application/octet-stream";
  const gz = /\bgzip\b/.test(String(req.headers["accept-encoding"])) && /^(text|application\/json|image\/svg)/.test(type);
  const headers = { "content-type": type, "x-content-type-options": "nosniff", "cache-control": /\.[0-9a-f]{10}\./.test(file) || file.includes("/assets/") ? "public, max-age=31536000, immutable" : "no-cache" };
  if (gz) headers["content-encoding"] = "gzip";
  res.writeHead(200, headers);
  if (req.method === "HEAD") return res.end();
  const stream = createReadStream(file);
  (gz ? stream.pipe(createGzip()) : stream).pipe(res);
});
server.listen(port, "127.0.0.1", () => process.stdout.write(`serving ${dir} at http://127.0.0.1:${port}${base}\n`));
