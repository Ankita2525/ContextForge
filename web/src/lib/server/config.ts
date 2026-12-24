import "server-only";

export type ServerConfig = {
  apiBase: string;
  sandboxEnabled: boolean;
  profile: string;
  timeoutMs: number;
};

const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]", "::1"]);

export class ConfigError extends Error {}

/** Server-only configuration. The API base is never sent to the browser. A non-loopback API is
 * refused unless explicitly allowed, and the sandbox can never be enabled on a `public` profile. */
export function serverConfig(env: NodeJS.ProcessEnv = process.env): ServerConfig {
  const raw = env.CONTEXTFORGE_API_BASE ?? "http://127.0.0.1:8000";
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new ConfigError("CONTEXTFORGE_API_BASE is not a valid URL");
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") throw new ConfigError("unsupported API scheme");
  if (url.username || url.password || url.search || url.hash || (url.pathname !== "/" && url.pathname !== "")) {
    throw new ConfigError("CONTEXTFORGE_API_BASE must be a bare origin");
  }
  if (!LOOPBACK.has(url.hostname) && env.CONTEXTFORGE_WEB_ALLOW_REMOTE_API !== "true") {
    throw new ConfigError("the API base must be a loopback address");
  }
  const profile = env.CONTEXTFORGE_WEB_PROFILE ?? "local";
  const sandboxEnabled = env.CONTEXTFORGE_WEB_SANDBOX === "true" && profile !== "public";
  const t = Number(env.CONTEXTFORGE_WEB_TIMEOUT_MS ?? 15000);
  const timeoutMs = Number.isFinite(t) ? Math.min(Math.max(t, 1000), 30000) : 15000;
  return { apiBase: url.origin, sandboxEnabled, profile, timeoutMs };
}
