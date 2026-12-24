import type { ReactNode } from "react";
import type { Failure } from "@/lib/client";
import { failureText } from "@/lib/messages";
import { AlertIcon, InfoIcon } from "./Icons";

export function Banner({ tone, title, children }: { tone: "info" | "warn" | "danger"; title?: string; children?: ReactNode }) {
  return (
    <div className={`banner ${tone}`} role={tone === "danger" ? "alert" : "status"}>
      {tone === "info" ? <InfoIcon /> : <AlertIcon />}
      <div>
        {title ? <strong className="banner-title">{title}</strong> : null}
        {children}
      </div>
    </div>
  );
}

export function FailureBanner({ failure, onRetry }: { failure: Failure; onRetry?: () => void }) {
  const t = failureText(failure);
  return (
    <Banner tone="danger" title={t.title}>
      <p>{t.body}</p>
      {failure.requestId && failure.requestId !== "proxy" ? <p className="small">Request ID: {failure.requestId}</p> : null}
      {onRetry ? (
        <button className="btn sm secondary" type="button" onClick={onRetry}>
          Try again
        </button>
      ) : null}
    </Banner>
  );
}
