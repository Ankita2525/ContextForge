const pad = (n: number) => String(n).padStart(2, "0");

/** Deterministic UTC timestamp (no locale/timezone dependence, so server and client render the
 * same text). Unparseable or missing values are reported as "unknown", never guessed. */
export function formatUtc(iso: string | null | undefined, seconds = false): string {
  if (!iso) return "unknown";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "unknown";
  const base = `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
  return `${base}${seconds ? `:${pad(d.getUTCSeconds())}` : ""} UTC`;
}

export function shortId(s: string, n = 12): string {
  return s.length > n ? `${s.slice(0, n)}…` : s;
}

/** Last path segment of `owner/repo` style keys such as `gitdocs:fastapi/fastapi`. */
export function sourceLabel(sourceKey: string): string {
  const [kind, rest = sourceKey] = sourceKey.split(":", 2);
  const what = kind === "gitdocs" ? "Documentation" : kind === "github" ? "Issues" : "Source";
  return `${what} · ${rest}`;
}
