/// <reference lib="webworker" />
/** Web Worker host: the whole engine runs off the UI thread. */
import { ArtifactError } from "./artifact.ts";
import { EngineCore, type SearchRequest } from "./core.ts";

type Msg =
  | { id: number; type: "init"; baseUrl: string }
  | { id: number; type: "search"; req: SearchRequest }
  | { id: number; type: "explain"; sid: string; query: string }
  | { id: number; type: "notices" };

const core = new EngineCore();
const scope = self as unknown as DedicatedWorkerGlobalScope;

scope.onmessage = async (e: MessageEvent<Msg>) => {
  const m = e.data;
  try {
    let result: unknown;
    if (m.type === "init") result = await core.load(m.baseUrl, (u, i) => fetch(u, i), (stage) => scope.postMessage({ id: m.id, progress: stage }));
    else if (m.type === "search") result = core.search(m.req);
    else if (m.type === "explain") result = core.explain(m.sid, m.query);
    else result = core.notices;
    scope.postMessage({ id: m.id, ok: true, result });
  } catch (err) {
    const code = err instanceof ArtifactError ? err.code : "corrupt";
    scope.postMessage({ id: m.id, ok: false, error: { code, message: err instanceof ArtifactError ? err.message : "unexpected engine error" } });
  }
};
