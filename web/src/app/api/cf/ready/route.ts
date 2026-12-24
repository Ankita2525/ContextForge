import { forward, originProblem } from "@/lib/server/proxy";

export const dynamic = "force-dynamic";

export async function GET(req: Request): Promise<Response> {
  const blocked = originProblem(req);
  if (blocked) return blocked;
  return forward({ path: "/readyz", method: "GET", readiness: true });
}
