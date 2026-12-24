"use client";

import { contextPublic } from "@/lib/client";
import { ContextPanel } from "./ContextPanel";

export function ContextExplorer() {
  return (
    <>
      <div className="hero page-intro">
        <h1>Context API explorer</h1>
        <p className="lede">
          Send a real <code>POST /v1/public/context</code> request. Inspect verified evidence, its citations and token budget. Retrieval only, no generated answers.
        </p>
      </div>
      <div style={{ marginTop: 22 }}>
        <ContextPanel scope="public" run={(p, s) => contextPublic(p, s)} />
      </div>
    </>
  );
}
