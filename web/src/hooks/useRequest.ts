"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { Failure, Result } from "@/lib/client";

export type ReqState<T> =
  | { status: "idle" }
  | { status: "loading"; previous?: T }
  | { status: "done"; data: T }
  | { status: "error"; failure: Failure };

/** One in-flight request at a time: a new `run` aborts the previous fetch, and a late response
 * from a superseded request can never overwrite newer state (guarded by a sequence number as
 * well as the abort signal). */
export function useRequest<T>() {
  const [state, setState] = useState<ReqState<T>>({ status: "idle" });
  const seq = useRef(0);
  const ctrl = useRef<AbortController | null>(null);

  const cancel = useCallback(() => {
    ctrl.current?.abort();
    ctrl.current = null;
    seq.current += 1;
  }, []);

  const reset = useCallback(() => {
    cancel();
    setState({ status: "idle" });
  }, [cancel]);

  const run = useCallback(
    async (fn: (signal: AbortSignal) => Promise<Result<T>>) => {
      ctrl.current?.abort();
      const c = new AbortController();
      ctrl.current = c;
      const id = ++seq.current;
      setState((s) => ({ status: "loading", previous: s.status === "done" ? s.data : s.status === "loading" ? s.previous : undefined }));
      const r = await fn(c.signal);
      if (id !== seq.current) return; // superseded or cancelled: discard
      if (r.ok) setState({ status: "done", data: r.data });
      else if (r.failure.kind === "aborted") return;
      else setState({ status: "error", failure: r.failure });
    },
    [],
  );

  useEffect(() => () => cancel(), [cancel]);
  return { state, run, cancel, reset };
}
