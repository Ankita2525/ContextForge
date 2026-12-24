import { forward, originProblem, parseContextBody } from "@/lib/server/proxy";

export const dynamic = "force-dynamic";

export async function POST(req: Request): Promise<Response> {
  const blocked = originProblem(req);
  if (blocked) return blocked;
  const body = await parseContextBody(req);
  if (!body.ok) return body.response;
  return forward({ path: "/v1/public/context", method: "POST", body: body.value });
}
