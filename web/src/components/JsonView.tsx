"use client";

import { useState } from "react";
import { CopyIcon } from "./Icons";

/** Pretty JSON rendered as escaped text inside <pre>: never interpreted as HTML or script. */
export function JsonView({ value, label }: { value: unknown; label: string }) {
  const text = JSON.stringify(value, null, 2);
  const [copied, setCopied] = useState<"idle" | "ok" | "fail">("idle");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied("ok");
    } catch {
      setCopied("fail");
    }
    setTimeout(() => setCopied("idle"), 2000);
  };
  return (
    <div>
      <div className="row">
        <button type="button" className="btn sm secondary" onClick={copy}>
          <CopyIcon /> Copy {label}
        </button>
        <span className="small" role="status">{copied === "ok" ? "Copied." : copied === "fail" ? "Copy is not available in this browser." : ""}</span>
      </div>
      <pre className="code" tabIndex={0} aria-label={`${label} (JSON)`}>{text}</pre>
    </div>
  );
}
