"use client";

import { useCallback, useEffect } from "react";
import { getReady, getSources } from "@/lib/client";
import { safeHref } from "@/lib/safe";
import { formatUtc, shortId, sourceLabel } from "@/lib/format";
import type { Ready, SourceStatus, SourcesResponse } from "@/lib/schemas";
import { useRequest } from "@/hooks/useRequest";
import { Banner, FailureBanner } from "./Banner";
import { SourceLink } from "./SourceLink";

const asNum = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const asText = (v: unknown): string | null => (typeof v === "string" ? v : null);

function statusBadge(s: string) {
  const ok = s === "ok";
  return <span className={`badge ${ok ? "ok" : "bad"}`}>{s === "never" ? "never synced" : s}</span>;
}

function Source({ s }: { s: SourceStatus }) {
  const snap = s.snapshot;
  const isDocs = s.source_type === "doc_section";
  const fetch = (s.last_run as { fetch?: Record<string, unknown> }).fetch;
  const boot = s.bootstrap;
  const licence = safeHref(s.repository_license_url);
  return (
    <article className="source-card" data-testid="source">
      <h3>
        {sourceLabel(s.source_key)} {statusBadge(s.last_status)}
        <span className={`badge ${isDocs ? "docs" : "issue"}`}>{isDocs ? "pinned snapshot" : "incremental sync · local-only excerpts"}</span>
      </h3>
      <table className="kv"><tbody>
        <tr><th>Last attempt</th><td>{formatUtc(s.last_attempt_at, true)}</td></tr>
        <tr><th>Last complete success</th><td>{formatUtc(s.last_success_at, true)}</td></tr>
        {isDocs && snap ? (
          <>
            <tr><th>Pinned commit</th><td><code>{shortId(asText(snap.pinned_commit) ?? "unknown", 12)}</code>{asText(snap.ingested_commit) && snap.ingested_commit === snap.pinned_commit ? " (ingested = pinned)" : " (ingested differs from pinned)"}</td></tr>
            <tr><th>Commit time (source)</th><td>{formatUtc(asText(snap.commit_time), true)}</td></tr>
            <tr><th>Contents</th><td>{asNum(snap.documents) ?? "?"} pages · {asNum(snap.sections) ?? "?"} sections</td></tr>
            <tr><th>Corpus fingerprint</th><td><code>{shortId(asText(snap.corpus_fingerprint_sha256) ?? "unknown", 16)}</code></td></tr>
          </>
        ) : null}
        {!isDocs ? (
          <>
            <tr><th>Source-update watermark</th><td>{s.checkpoint_since ? formatUtc(s.checkpoint_since, true) : "none"}</td></tr>
            {boot ? <tr><th>First-run scope</th><td>{asText(boot.scope)?.replace("_", " ") ?? "unknown"}{boot.history_complete === false ? " · older history not backfilled" : ""}</td></tr> : null}
            {fetch ? <tr><th>Last run</th><td>{asNum(fetch.requests) ?? "?"} requests · {asNum(fetch.items_seen) ?? "?"} items seen{fetch.not_modified === true ? " · not modified (HTTP 304)" : ""}</td></tr> : null}
          </>
        ) : null}
        <tr><th>Last error</th><td>{s.last_error ?? "none recorded"}</td></tr>
        <tr><th>Rights</th><td>{s.rights_status} · repository licence {licence.kind === "link" ? <a href={licence.href} target="_blank" rel="noopener noreferrer">{s.repository_license_spdx}</a> : <span>{s.repository_license_spdx} (link withheld)</span>}</td></tr>
      </tbody></table>
      {isDocs && snap && asText(snap.semantics) ? <p className="small">{asText(snap.semantics)}.</p> : null}
      <p className="small">{s.attribution}</p>
      <p><SourceLink url={s.source_url} label="Upstream source" /></p>
    </article>
  );
}

export function SourcesView() {
  const src = useRequest<SourcesResponse>();
  const rdy = useRequest<Ready>();
  const load = useCallback(() => {
    void src.run((s) => getSources(s));
    void rdy.run((s) => getReady(s));
  }, [src, rdy]);
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <>
      <div className="hero page-intro">
        <h1>Source status</h1>
        <p className="lede">Inspect source snapshots, synchronisation and retrieval readiness. All status values come from the API.</p>
      </div>

      <div className="sources-layout">
      <section className="readiness-column" aria-label="Readiness">
        <h2>Service readiness</h2>
        {rdy.state.status === "error" ? <FailureBanner failure={rdy.state.failure} onRetry={load} /> : null}
        {rdy.state.status === "done" ? (
          <div className="panel">
            <p><span className={`badge ${rdy.state.data.status === "ready" ? "ok" : "bad"}`}>{rdy.state.data.status === "ready" ? "ready" : "not ready"}</span></p>
            <table className="kv"><tbody>
              {Object.entries(rdy.state.data.checks).map(([k, v]) => <tr key={k}><th>{k}</th><td>{v.ok ? "ok" : "failing"} · {v.detail}</td></tr>)}
              {Object.entries(rdy.state.data.capabilities).map(([k, v]) => <tr key={k}><th>{k} search</th><td>{v.ok ? "available" : "unavailable"} · {v.detail}</td></tr>)}
            </tbody></table>
            <p className="small">Vector coverage counts only the public corpus.</p>
          </div>
        ) : null}
      </section>

      <section className="source-column" aria-label="Sources">
        <h2>Sources</h2>
        {src.state.status === "loading" ? <div className="skeleton" /> : null}
        {src.state.status === "error" ? <FailureBanner failure={src.state.failure} onRetry={load} /> : null}
        {src.state.status === "done" ? (
          <>
            <Banner tone="info" title="How to read freshness">
              <p>{src.state.data.note}</p>
              <p>Documentation is a <b>pinned snapshot</b>: it is as current as the pinned upstream commit, not as the upstream project today. {src.state.data.sources.some((x) => x.source_type === "github_issue") ? "Issues are synchronised on demand with a checkpoint, not in real time. Neither is changed by searching." : "Nothing is changed by searching."} Separately, <b>every result is verified against the source of record at query time</b>: that proves the displayed text is the stored current version, not that the upstream project has not changed since the last sync.</p>
            </Banner>
            {src.state.data.sources.map((s) => <Source key={s.source_key} s={s} />)}
          </>
        ) : null}
      </section>
      </div>
    </>
  );
}
