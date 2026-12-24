import react from "@vitejs/plugin-react";
import { resolve } from "node:path";
import { defineConfig } from "vite";

const here = import.meta.dirname;

// Static, relative-base build: works from any sub-path (GitHub Pages project sites included) and
// from a plain file server. `public/data` is the generated, versioned snapshot artifact.
export default defineConfig({
  root: here,
  base: "./",
  plugins: [react()],
  publicDir: resolve(here, "public"),
  build: {
    outDir: resolve(here, "dist"),
    emptyOutDir: true,
    target: "es2022",
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false }, // the polyfill is an inline script; the page CSP forbids those
    sourcemap: false,
  },
  worker: { format: "es" },
  server: { fs: { allow: [resolve(here, "..")] } },
});
