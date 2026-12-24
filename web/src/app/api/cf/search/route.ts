import { forward, originProblem, parseSearchParams } from "@/lib/server/proxy";

export const dynamic = "force-dynamic";

export async function GET(req: Request): Promise<Response> {
  const blocked = originProblem(req);
  if (blocked) return blocked;
  const parsed = parseSearchParams(new URL(req.url).searchParams, false);
  if (!parsed.ok) return parsed.response;
  return forward({ path: "/v1/public/search", method: "GET", query: parsed.value });
}
