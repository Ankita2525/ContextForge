import { serverConfig } from "@/lib/server/config";
import { json, jsonError, originProblem } from "@/lib/server/proxy";

export const dynamic = "force-dynamic";

/** The only configuration the browser learns: whether the local sandbox tab is enabled. */
export async function GET(req: Request): Promise<Response> {
  const blocked = originProblem(req);
  if (blocked) return blocked;
  try {
    const c = serverConfig();
    return json(200, { sandboxEnabled: c.sandboxEnabled, profile: c.profile });
  } catch {
    return jsonError(500, "config_error", "the web server is misconfigured");
  }
}
