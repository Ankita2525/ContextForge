import { serverConfig } from "@/lib/server/config";
import { forward, jsonError, originProblem, parseSearchParams, tokenFrom } from "@/lib/server/proxy";

export const dynamic = "force-dynamic";

export async function GET(req: Request): Promise<Response> {
  const blocked = originProblem(req);
  if (blocked) return blocked;
  try {
    if (!serverConfig().sandboxEnabled) return jsonError(404, "sandbox_disabled", "the local sandbox is not enabled");
  } catch {
    return jsonError(500, "config_error", "the web server is misconfigured");
  }
  const tok = tokenFrom(req);
  if (!tok.ok) return tok.response;
  const parsed = parseSearchParams(new URL(req.url).searchParams, true);
  if (!parsed.ok) return parsed.response;
  return forward({ path: "/v1/sandbox/search", method: "GET", query: parsed.value, token: tok.token });
}
