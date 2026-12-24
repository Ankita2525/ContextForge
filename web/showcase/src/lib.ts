export type Page = "search" | "evidence" | "notices";
export type Route = { page: Page; params: URLSearchParams };

/** `#/evidence`, `#/?q=a%20b&source=fastapi%2Ffastapi` ... (hash routing: no server rewrites needed). */
export function parseHash(hash: string): Route {
  const raw = hash.replace(/^#/, "");
  const qi = raw.indexOf("?");
  const path = (qi >= 0 ? raw.slice(0, qi) : raw).replace(/^\/+|\/+$/g, "");
  const params = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : "");
  const page: Page = path === "evidence" ? "evidence" : path === "notices" ? "notices" : "search";
  return { page, params };
}

export function hashFor(page: Page, params?: Record<string, string | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params ?? {})) if (v) q.set(k, v);
  const s = q.toString();
  return `#/${page === "search" ? "" : page}${s ? `?${s}` : ""}`;
}

export function formatUtc(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

export const kb = (bytes: number): string => (bytes >= 1048576 ? `${(bytes / 1048576).toFixed(2)} MB` : `${(bytes / 1024).toFixed(1)} KB`);
export const f3 = (n: number): string => n.toFixed(3);
export const f2 = (n: number): string => n.toFixed(2);

export type Theme = "system" | "light" | "dark";
export function readTheme(): Theme {
  try {
    const t = localStorage.getItem("cf-theme");
    return t === "light" || t === "dark" ? t : "system";
  } catch {
    return "system";
  }
}
export function applyTheme(t: Theme): void {
  if (t === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", t);
  try {
    if (t === "system") localStorage.removeItem("cf-theme");
    else localStorage.setItem("cf-theme", t);
  } catch {
    /* storage unavailable: the choice lasts for this page view only */
  }
}

/** Short, human names for repositories (labels only; never used for access decisions). */
export const REPO_LABEL: Record<string, string> = {
  "fastapi/fastapi": "FastAPI docs",
  "opensearch-project/documentation-website": "OpenSearch docs",
};
export const repoLabel = (repo: string): string => REPO_LABEL[repo] ?? repo;
