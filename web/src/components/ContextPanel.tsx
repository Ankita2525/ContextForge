"use client";

import { useId, useState, type FormEvent } from "react";
import type { ContextParams, Result } from "@/lib/client";
import { formatUtc } from "@/lib/format";
import { LIMITS, MODES, MODE_INFO, type Mode } from "@/lib/limits";
import type { ContextResponse } from "@/lib/schemas";
import { useRequest } from "@/hooks/useRequest";
import { Banner, FailureBanner } from "./Banner";
import { JsonView } from "./JsonView";
import { SourceLink } from "./SourceLink";
import { Snippet } from "./Snippet";

export function curlExample(scope: "public" | "sandbox", p: ContextParams): string {
  const body = JSON.stringify({ query: p.query, mode: p.mode, max_items: p.max_items, token_budget: p.token_budget, allow_degraded: p.allow_degraded }).replace(/'/g, "'\\''");
  const lines = [`curl -s -X POST "$CONTEXTFORGE_API/v1/${scope}/context" \\`, `  -H 'content-type: application/json' \\`];
  if (scope === "sandbox") lines.push(`  -H "Authorization: Bearer $CF_DEMO_TOKEN" \\`);
  lines.push(`  -d '${body}'`);
  return lines.join("\n");
}

type Props = {
  scope: "public" | "sandbox";
  run: (p: ContextParams, signal: AbortSignal) => Promise<Result<ContextResponse>>;
  /** Called with the HTTP-level failure so a parent can react (e.g. clear a rejected token). */
  onFailure?: (kind: string) => void;
  disabled?: boolean;
  defaultQuery?: string;
};

export function ContextPanel({ scope, run, onFailure, disabled, defaultQuery = "" }: Props) {
  const fieldId = useId();
  const [query, setQuery] = useState(defaultQuery);
  const [mode, setMode] = useState<Mode>("hybrid");
  const [items, setItems] = useState<number>(LIMITS.itemsDefault);
  const [budget, setBudget] = useState<number>(LIMITS.budgetDefault);
  const [degraded, setDegraded] = useState(false);
  const [sent, setSent] = useState<ContextParams | null>(null);
  const req = useRequest<ContextResponse>();

  const valid = query.trim().length > 0 && items >= LIMITS.itemsMin && items <= LIMITS.itemsMax && budget >= LIMITS.budgetMin && budget <= LIMITS.budgetMax;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!valid || disabled) return;
    const p: ContextParams = { query: query.trim(), mode, max_items: items, token_budget: budget, allow_degraded: degraded };
    setSent(p);
    void req.run(async (signal) => {
      const r = await run(p, signal);
      if (!r.ok && !signal.aborted) onFailure?.(r.failure.kind);
      return r;
    });
  };

  const data = req.state.status === "done" ? req.state.data : null;
  const loading = req.state.status === "loading";
  const b = data?.budget;

  return (
    <div className="grid2 context-grid">
      <section aria-label="Request" className="context-request">
        <form onSubmit={submit} className="panel request-panel" aria-label="Context request" noValidate>
          <div className="section-heading"><h2>Request</h2><code className="method-label">POST</code></div>
          <div className="field">
            <label htmlFor={`cx-q-${fieldId}`}>Query</label>
            <input id={`cx-q-${fieldId}`} placeholder="e.g. request validation" value={query} maxLength={LIMITS.maxQueryChars} onChange={(e) => setQuery(e.target.value)} autoComplete="off" />
          </div>
          <fieldset style={{ marginTop: 12 }}>
            <legend>Mode</legend>
            <div className="seg" role="radiogroup" aria-label="Context mode">
              {MODES.map((m) => (
                <label key={m}>
                  <input type="radio" name={`cx-mode-${fieldId}`} checked={mode === m} onChange={() => setMode(m)} />
                  <span>{MODE_INFO[m].label}</span>
                </label>
              ))}
            </div>
          </fieldset>
          <div className="controls">
            <div className="field">
              <label htmlFor={`cx-i-${fieldId}`}>Max items ({LIMITS.itemsMin}–{LIMITS.itemsMax})</label>
              <input id={`cx-i-${fieldId}`} type="number" min={LIMITS.itemsMin} max={LIMITS.itemsMax} value={items} onChange={(e) => setItems(Number(e.target.value))} />
            </div>
            <div className="field">
              <label htmlFor={`cx-b-${fieldId}`}>Budget, estimated tokens ({LIMITS.budgetMin}–{LIMITS.budgetMax})</label>
              <input id={`cx-b-${fieldId}`} type="number" min={LIMITS.budgetMin} max={LIMITS.budgetMax} value={budget} onChange={(e) => setBudget(Number(e.target.value))} />
            </div>
          </div>
          <label className="check" style={{ marginTop: 10 }}>
            <input type="checkbox" checked={degraded} onChange={(e) => setDegraded(e.target.checked)} />
            <span>Allow a labelled keyword fallback if semantic search is unavailable.</span>
          </label>
          <p className="hint">
            The budget is the <b>estimated tokens of the evidence JSON</b> (a conservative heuristic, not a model tokenizer and not a cost). The default is {LIMITS.budgetDefault}. Each item&apos;s full JSON is charged, so one item costs roughly 400–600 estimated tokens and a small budget can legitimately return nothing. A separate serialized-size cap (default {LIMITS.contextByteCap / 1024} KiB) also applies.
          </p>
          <button className="btn" type="submit" disabled={!valid || loading || disabled}>{loading ? "Requesting…" : "Fetch evidence"}</button>
          {!valid ? <p className="hint" role="note">Enter a query and keep items and budget within the shown ranges.</p> : null}
        </form>
        {sent ? (
          <div className="panel">
            <h2>Equivalent request</h2>
            <p className="small">{scope === "sandbox" ? "Placeholders only: issue a demo token with the operator CLI and keep it out of shell history." : "The public route needs no credentials."} Set <code>CONTEXTFORGE_API</code> to your API address.</p>
            <pre className="code" tabIndex={0}>{curlExample(scope, sent)}</pre>
          </div>
        ) : null}
      </section>

      <section className="context-response" aria-label="Response" aria-live="polite" aria-busy={loading}>
        {req.state.status === "idle" ? <div className="empty"><h3>No request yet</h3><p>Fetch evidence to see verified, cited, budgeted passages exactly as the API returns them. No answer is generated: this is the retrieval layer an AI application would call.</p></div> : null}
        {req.state.status === "error" ? <FailureBanner failure={req.state.failure} /> : null}
        {loading ? <div className="skeleton" /> : null}
        {data && b ? (
          <>
            <div className="panel budget-panel">
              <div className="section-heading"><h2>Budget</h2><span className="small">Estimated evidence JSON tokens</span></div>
              <div className="meter" role="img" aria-label={`${b.used} of ${b.limit} estimated tokens used`}>
                <i style={{ width: `${b.limit ? Math.min(100, (100 * b.used) / b.limit) : 0}%` }} />
              </div>
              <div className="stats">
                <span>Limit <b>{b.limit}</b></span><span>Used <b>{b.used}</b></span><span>Remaining <b>{b.remaining}</b></span>
                <span>Items returned <b>{data.evidence.length}</b></span>
                <span>Truncated <b>{b.items_truncated}</b></span>
                <span>Omitted for budget/size <b>{b.items_omitted_for_budget}</b></span>
              </div>
              <p className="small">Unit: {b.unit.replace("_", " ")} · counts: {b.counts}. Estimator: <code>{b.estimator}</code>.</p>
              {data.incomplete ? <p className="small"><b>incomplete</b>: the retrieval window was full, more verified results exist, or items were omitted for budget or size. It does not mean anything was hidden for permission reasons.</p> : <p className="small">Not marked incomplete (this does not promise the window held every relevant document).</p>}
              <p className="small">Mode served: {data.mode_served}{data.degraded ? ` (degraded from ${data.degraded.requested}: ${data.degraded.reason})` : ""} · verified {formatUtc(data.verification.verified_at, true)} · {Math.round(data.took_ms)} ms</p>
            </div>
            {data.degraded ? <Banner tone="warn" title="Labelled keyword fallback">Semantic retrieval was unavailable, so the evidence below comes from keyword retrieval.</Banner> : null}
            {data.evidence.length === 0 ? (
              <div className="empty"><h3>No evidence returned</h3><p>Either nothing matched, or every item exceeded the remaining budget. Try a larger budget (items cost roughly 400–600 estimated tokens each) or a different query.</p></div>
            ) : (
              <ul className="results">
                {data.evidence.map((e) => (
                  <li key={e.citation.source_id + e.rank} className="card" data-testid="evidence">
                    <div className="top">
                      <span className="rank">#{e.rank}</span>
                      <h3>{e.title}</h3>
                      {e.citation.synthetic ? <span className="badge synthetic">Synthetic</span> : null}
                      {e.text_truncated ? <span className="badge">truncated</span> : null}
                    </div>
                    <p className="path">{e.citation.label}</p>
                    <Snippet html={escapeForSnippet(e.text)} />
                    <div className="meta">
                      <span>{e.estimated_tokens} est. tokens</span>
                      <span>Version {e.version_seq}</span>
                      <span>Source updated {formatUtc(e.freshness.source_updated_at)}</span>
                      <span>Indexed {formatUtc(e.freshness.indexed_at)}</span>
                      <span>lexical #{e.ranking.lexical_rank ?? "—"} · vector #{e.ranking.vector_rank ?? "—"}</span>
                    </div>
                    <div className="actions"><SourceLink url={e.citation.url} label="Cited source" /></div>
                  </li>
                ))}
              </ul>
            )}
            <p className="small">{data.handling}</p>
            <div className="panel"><h2>Response JSON</h2><JsonView value={data} label="response JSON" /></div>
          </>
        ) : null}
      </section>
    </div>
  );
}

/** Context evidence text is PLAIN text (not escaped HTML): escape it so the shared snippet
 * renderer shows it literally, with no <mark> interpretation of anything inside the source text. */
export function escapeForSnippet(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
