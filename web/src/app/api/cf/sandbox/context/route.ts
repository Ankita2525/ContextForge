import { serverConfig } from "@/lib/server/config";
import { forward, jsonError, originProblem, parseContextBody, tokenFrom } from "@/lib/server/proxy";

export const dynamic = "force-dynamic";

export async function POST(req: Request): Promise<Response> {
  const blocked = originProblem(req);
  if (blocked) return blocked;
  try {
    if (!serverConfig().sandboxEnabled) return jsonError(404, "sandbox_disabled", "the local sandbox is not enabled");
  } catch {
    return jsonError(500, "config_error", "the web server is misconfigured");
  }
  const tok = tokenFrom(req);
  if (!tok.ok) return tok.response;
  const body = await parseContextBody(req);
  if (!body.ok) return body.response;
  return forward({ path: "/v1/sandbox/context", method: "POST", body: body.value, token: tok.token });
}
