/** Main-thread handle to the engine. Prefers a Web Worker; runs the identical core in-process
 * only when Workers are unavailable (and says so), so ranking never blocks typing when it can be
 * avoided. */
import { ArtifactError, type ErrorCode } from "./artifact.ts";
import { EngineCore, type ExplainResponse, type Info, type LoadStage, type SearchRequest, type SearchResponse } from "./core.ts";

export type EngineMode = "worker" | "main-thread";
export interface Engine {
  readonly mode: EngineMode;
  init(onStage?: (s: LoadStage) => void): Promise<Info>;
  search(req: SearchRequest): Promise<SearchResponse>;
  explain(sid: string, query: string): Promise<ExplainResponse>;
  notices(): Promise<string>;
  dispose(): void;
}

class InProcess implements Engine {
  readonly mode = "main-thread" as const;
  private core = new EngineCore();
  private baseUrl: string;
  constructor(baseUrl: string) {
    this.baseUrl = baseUrl;
  }
  init(onStage?: (s: LoadStage) => void) {
    return this.core.load(this.baseUrl, (u, i) => fetch(u, i), onStage);
  }
  async search(req: SearchRequest) { return this.core.search(req); }
  async explain(sid: string, query: string) { return this.core.explain(sid, query); }
  async notices() { return this.core.notices; }
  dispose() {}
}

class Remote implements Engine {
  readonly mode = "worker" as const;
  private seq = 0;
  private pending = new Map<number, { ok(v: unknown): void; fail(e: ArtifactError): void; stage?: (s: LoadStage) => void }>();
  private worker: Worker;
  private baseUrl: string;
  constructor(worker: Worker, baseUrl: string) {
    this.worker = worker;
    this.baseUrl = baseUrl;
    worker.onmessage = (e: MessageEvent) => {
      const m = e.data as { id: number; ok?: boolean; result?: unknown; error?: { code: ErrorCode; message: string }; progress?: LoadStage };
      const p = this.pending.get(m.id);
      if (!p) return;
      if (m.progress) return p.stage?.(m.progress);
      this.pending.delete(m.id);
      if (m.ok) p.ok(m.result);
      else p.fail(new ArtifactError(m.error?.code ?? "corrupt", m.error?.message ?? "engine error"));
    };
    worker.onerror = () => {
      for (const p of this.pending.values()) p.fail(new ArtifactError("missing", "the search worker failed to start"));
      this.pending.clear();
    };
  }
  private call<T>(msg: Record<string, unknown>, stage?: (s: LoadStage) => void): Promise<T> {
    const id = ++this.seq;
    return new Promise<T>((ok, fail) => {
      this.pending.set(id, { ok: ok as (v: unknown) => void, fail, stage });
      this.worker.postMessage({ id, ...msg });
    });
  }
  init(onStage?: (s: LoadStage) => void) { return this.call<Info>({ type: "init", baseUrl: this.baseUrl }, onStage); }
  search(req: SearchRequest) { return this.call<SearchResponse>({ type: "search", req }); }
  explain(sid: string, query: string) { return this.call<ExplainResponse>({ type: "explain", sid, query }); }
  notices() { return this.call<string>({ type: "notices" }); }
  dispose() { this.worker.terminate(); this.pending.clear(); }
}

export function createEngine(baseUrl: string, opts: { forceMainThread?: boolean } = {}): Engine {
  if (!opts.forceMainThread && typeof Worker !== "undefined") {
    try {
      return new Remote(new Worker(new URL("./worker.ts", import.meta.url), { type: "module" }), baseUrl);
    } catch {
      /* fall through to the labelled in-process engine */
    }
  }
  return new InProcess(baseUrl);
}
