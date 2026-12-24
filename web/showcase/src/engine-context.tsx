import { createContext, useContext } from "react";
import type { Engine } from "./engine/client.ts";
import type { Info } from "./engine/core.ts";

export type Ready = { engine: Engine; info: Info };
export const EngineContext = createContext<Ready | null>(null);
export function useEngine(): Ready {
  const v = useContext(EngineContext);
  if (!v) throw new Error("engine not ready");
  return v;
}
