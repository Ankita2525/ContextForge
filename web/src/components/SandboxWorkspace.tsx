"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { contextSandbox, getConfig, searchSandbox, type Failure } from "@/lib/client";
import { formatUtc } from "@/lib/format";
import { LIMITS, MODES, MODE_INFO, type Mode, type Unit } from "@/lib/limits";
import type { SearchResponse, WebConfig } from "@/lib/schemas";
import { useRequest } from "@/hooks/useRequest";
import { Banner, FailureBanner } from "./Banner";
import { ContextPanel } from "./ContextPanel";
import { LockIcon } from "./Icons";
import { Snippet } from "./Snippet";
import { SourceLink } from "./SourceLink";

type SlotId = "A" | "B";
type Baseline = { at: string; items: { source_id: string; version_seq: number; rank: number; title: string }[] };

function toBaseline(r: SearchResponse): Baseline {
  return { at: r.verification.verified_at, items: r.results.map((x) => ({ source_id: x.source_id, version_seq: x.version_seq, rank: x.rank, title: x.title })) };
}

export type DiffRow = { source_id: string; title: string; change: "unchanged" | "new" | "not returned now" | "new version" | "moved" };

export function diffBaseline(base: Baseline, now: SearchResponse): DiffRow[] {
  const before = new Map(base.items.map((i) => [i.source_id, i]));
  const rows: DiffRow[] = [];
  for (const r of now.results) {
    const b = before.get(r.source_id);
    if (!b) rows.push({ source_id: r.source_id, title: r.title, change: "new" });
    else if (b.version_seq !== r.version_seq) rows.push({ source_id: r.source_id, title: r.title, change: "new version" });
    else if (b.rank !== r.rank) rows.push({ source_id: r.source_id, title: r.title, change: "moved" });
    else rows.push({ source_id: r.source_id, title: r.title, change: "unchanged" });
    before.delete(r.source_id);
  }
  for (const b of before.values()) rows.push({ source_id: b.source_id, title: b.title, change: "not returned now" });
  return rows;
}

function Slot({
  id,
  token,
  setToken,
  state,
  baseline,
  onBaseline,
  q,
}: {
  id: SlotId;
  token: string;
  setToken: (t: string) => void;
  state: ReturnType<typeof useRequest<SearchResponse>>["state"];
  baseline: Baseline | null;
  onBaseline: (b: Baseline | null) => void;
  q: string;
}) {
  const shapeOk = LIMITS.tokenPattern.test(token);
  const data = state.status === "done" ? state.data : null;
  const diff = useMemo(() => (data && baseline ? diffBaseline(baseline, data) : null), [data, baseline]);
  return (
    <section className="panel" aria-label={`Session ${id}`}>
      <h2><LockIcon /> Session {id}</h2>
      <div className="field">
        <label htmlFor={`tok-${id}`}>Demo token for session {id}</label>
        <input id={`tok-${id}`} type="password" value={token} onChange={(e) => setToken(e.target.value.trim())} autoComplete="off" spellCheck={false} placeholder="cfs_…" maxLength={64} />
      </div>
      <div className="row" style={{ marginTop: 8 }}>
        <span className={`badge ${token ? (shapeOk ? "ok" : "bad") : ""}`}>{token ? (shapeOk ? "token shape ok" : "does not look like a demo token") : "no token"}</span>
        <button type="button" className="btn sm ghost" onClick={() => { setToken(""); onBaseline(null); }} disabled={!token}>Clear token</button>
      </div>
      <p className="hint">Held in memory only: not stored, not in the URL, and cleared on reload, navigation, tab close or a rejected request.</p>

      {state.status === "loading" ? <div className="skeleton" /> : null}
      {state.status === "error" ? <FailureBanner failure={state.failure} /> : null}
      {data ? (
        <>
          <p className="small">
            Verified {formatUtc(data.verification.verified_at, true)} · {data.count} result{data.count === 1 ? "" : "s"} for “{q}”.
            {data.count === 0 ? " No results does not prove a document exists: the API never reveals hidden or denied documents." : ""}
          </p>
          <ul className="results">
            {data.results.map((r) => (
              <li key={r.record_id} className="card" data-testid="sandbox-result">
                <div className="top"><span className="rank">#{r.rank}</span><h3>{r.title}</h3><span className="badge synthetic">Synthetic</span></div>
                <p className="path">{r.source_id} · v{r.version_seq}</p>
                <Snippet html={r.snippet_html} />
                <div className="meta"><span>Updated {formatUtc(r.source_updated_at)}</span><span>Indexed {formatUtc(r.indexed_at)}</span></div>
                <div className="actions"><SourceLink url={r.source_url} /></div>
              </li>
            ))}
          </ul>
          <div className="row">
            <button type="button" className="btn sm secondary" onClick={() => onBaseline(toBaseline(data))}>Capture as “before”</button>
            {baseline ? <button type="button" className="btn sm ghost" onClick={() => onBaseline(null)}>Drop baseline</button> : null}
          </div>
          {diff && baseline ? (
            <div style={{ marginTop: 10 }}>
              <h3>Compared with “before” ({formatUtc(baseline.at, true)})</h3>
              <table className="arms" data-testid="diff">
                <thead><tr><th>Document</th><th>Change</th></tr></thead>
                <tbody>
                  {diff.map((d) => (
                    <tr key={d.source_id}><td>{d.title}<br /><code className="small">{d.source_id}</code></td><td className={d.change === "new" || d.change === "new version" ? "diff-add" : d.change === "not returned now" ? "diff-del" : ""}>{d.change}</td></tr>
                  ))}
                </tbody>
              </table>
              <p className="small">“Not returned now” means the document changed, was deleted, or this session lost access: the API deliberately does not say which, and a missing result is never evidence about what exists.</p>
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

export function SandboxWorkspace() {
  const [cfg, setCfg] = useState<WebConfig | null>(null);
  const [cfgError, setCfgError] = useState<Failure | null>(null);
  const [tokens, setTokens] = useState<Record<SlotId, string>>({ A: "", B: "" });
  const [credentialGeneration, setCredentialGeneration] = useState<Record<SlotId, number>>({ A: 0, B: 0 });
  const [baselines, setBaselines] = useState<Record<SlotId, Baseline | null>>({ A: null, B: null });
  const [q, setQ] = useState("");
  const [asked, setAsked] = useState("");
  const [mode, setMode] = useState<Mode>("hybrid");
  const [unit, setUnit] = useState<Unit>("section");
  const [view, setView] = useState<"search" | "context">("search");
  const [ctxSlot, setCtxSlot] = useState<SlotId>("A");
  const reqA = useRequest<SearchResponse>();
  const reqB = useRequest<SearchResponse>();
  const reqs = { A: reqA, B: reqB };
  const resetA = reqA.reset;
  const resetB = reqB.reset;

  useEffect(() => {
    const c = new AbortController();
    void getConfig(c.signal).then((r) => (r.ok ? setCfg(r.data) : r.failure.kind !== "aborted" ? setCfgError(r.failure) : undefined));
    // Tokens live only in component state; also drop them when the page is hidden or closed.
    const wipe = () => {
      setTokens({ A: "", B: "" });
      setBaselines({ A: null, B: null });
      setCredentialGeneration((g) => ({ A: g.A + 1, B: g.B + 1 }));
      resetA();
      resetB();
    };
    window.addEventListener("pagehide", wipe);
    return () => { c.abort(); window.removeEventListener("pagehide", wipe); };
  }, [resetA, resetB]);

  // A changed/cleared credential must not retain results or baselines from a prior principal.
  // A numeric generation remounts only that slot's ContextPanel; never use the token as a key.
  const changeToken = (id: SlotId, token: string) => {
    if (token === tokens[id]) return;
    reqs[id].reset();
    setBaselines((b) => ({ ...b, [id]: null }));
    setCredentialGeneration((g) => ({ ...g, [id]: g[id] + 1 }));
    setTokens((t) => ({ ...t, [id]: token }));
  };

  const onAuthFailure = useCallback((id: SlotId, kind: string) => {
    if (kind === "auth") { setTokens((t) => ({ ...t, [id]: "" })); setBaselines((b) => ({ ...b, [id]: null })); }
  }, []);

  const runSlot = (id: SlotId) => {
    const token = tokens[id];
    if (!q.trim() || !LIMITS.tokenPattern.test(token)) return;
    void reqs[id].run(async (signal) => {
      const r = await searchSandbox(token, { q: q.trim(), mode, unit, limit: LIMITS.pageSize, offset: 0, allowDegraded: false }, signal);
      if (!r.ok && !signal.aborted) onAuthFailure(id, r.failure.kind);
      return r;
    });
  };
  const onSubmit = (e: FormEvent, which: SlotId | "both") => {
    e.preventDefault();
    setAsked(q.trim());
    if (which === "both") { runSlot("A"); runSlot("B"); } else runSlot(which);
  };

  if (cfgError) return <FailureBanner failure={cfgError} />;
  if (!cfg) return <div className="skeleton" />;
  if (!cfg.sandboxEnabled) {
    return (
      <div className="hero">
        <h1>Synthetic sandbox</h1>
        <Banner tone="info" title="The sandbox is not enabled on this server">
          <p>It is off by default and is never available on a <code>public</code> profile. For local, synthetic-only experimentation start the web server with <code>CONTEXTFORGE_WEB_SANDBOX=true</code> (see <code>scripts/web-up.sh --sandbox</code>).</p>
        </Banner>
      </div>
    );
  }

  const ready = (id: SlotId) => LIMITS.tokenPattern.test(tokens[id]) && q.trim().length > 0;
  return (
    <>
      <div className="hero">
        <h1>Synthetic enterprise sandbox</h1>
        <p className="lede">Permission-aware search over invented tenants, documents and people. Each session below is an operator-issued demo token resolved to a principal by the API; this page cannot choose a tenant, a user or a group.</p>
      </div>
      <div className="sandbox-ribbon" role="note">
        <b>Everything here is synthetic and local.</b> No real company, customer or employee data exists in this project. The sandbox is independent of the public dataset on the Search page, and results change only when an operator changes authoritative data with the CLI.
      </div>

      <div className="row" role="tablist" aria-label="Sandbox view" style={{ marginBottom: 14 }}>
        <button role="tab" aria-selected={view === "search"} className={`btn sm ${view === "search" ? "" : "secondary"}`} onClick={() => setView("search")}>Permission-filtered search</button>
        <button role="tab" aria-selected={view === "context"} className={`btn sm ${view === "context" ? "" : "secondary"}`} onClick={() => setView("context")}>Context evidence</button>
      </div>

      {view === "search" ? (
        <form className="sandbox-console" onSubmit={(e) => onSubmit(e, "both")} aria-label="Sandbox search">
          <div className="searchbar">
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} maxLength={LIMITS.maxQueryChars} placeholder="e.g. scheduler durable queue" aria-label="Sandbox query" autoComplete="off" />
          </div>
          <div className="controls">
            <fieldset><legend>Mode</legend>
              <div className="seg" role="radiogroup" aria-label="Sandbox mode">
                {MODES.map((m) => (<label key={m}><input type="radio" name="sb-mode" checked={mode === m} onChange={() => setMode(m)} /><span>{MODE_INFO[m].label}</span></label>))}
              </div>
            </fieldset>
            <fieldset><legend>Granularity</legend>
              <div className="seg" role="radiogroup" aria-label="Sandbox granularity">
                {(["section", "document"] as const).map((u) => (<label key={u}><input type="radio" name="sb-unit" checked={unit === u} onChange={() => setUnit(u)} /><span>{u === "section" ? "Sections" : "Documents"}</span></label>))}
              </div>
            </fieldset>
          </div>
          <div className="row" style={{ marginTop: 12 }}>
            <button type="button" className="btn sm" disabled={!ready("A")} onClick={(e) => onSubmit(e, "A")}>Search as A</button>
            <button type="button" className="btn sm" disabled={!ready("B")} onClick={(e) => onSubmit(e, "B")}>Search as B</button>
            <button type="submit" className="btn sm secondary" disabled={!ready("A") || !ready("B")}>Search as both</button>
          </div>
          <div className="grid2 sandbox-sessions" style={{ marginTop: 18 }}>
            {(["A", "B"] as const).map((id) => (
              <Slot key={id} id={id} q={asked} token={tokens[id]} setToken={(t) => changeToken(id, t)} state={reqs[id].state} baseline={baselines[id]} onBaseline={(b) => setBaselines((s) => ({ ...s, [id]: b }))} />
            ))}
          </div>
        </form>
      ) : (
        <div>
          <div className="field" style={{ maxWidth: 360, marginBottom: 14 }}>
            <label htmlFor="ctx-slot">Session used for this request</label>
            <select id="ctx-slot" value={ctxSlot} onChange={(e) => setCtxSlot(e.target.value as SlotId)}>
              <option value="A">Session A</option><option value="B">Session B</option>
            </select>
          </div>
          {(["A", "B"] as const).map((id) => (
            <div key={id} style={{ display: ctxSlot === id ? "block" : "none" }}>
              <div className="field" style={{ maxWidth: 420, marginBottom: 10 }}>
                <label htmlFor={`ctx-tok-${id}`}>Demo token for session {id}</label>
                <input id={`ctx-tok-${id}`} type="password" value={tokens[id]} onChange={(e) => changeToken(id, e.target.value.trim())} autoComplete="off" spellCheck={false} placeholder="cfs_…" maxLength={64} />
              </div>
              <ContextPanel key={credentialGeneration[id]} scope="sandbox" disabled={!LIMITS.tokenPattern.test(tokens[id])} run={(p, s) => contextSandbox(tokens[id], p, s)} onFailure={(k) => {
                if (k === "auth") reqs[id].reset();
                onAuthFailure(id, k);
              }} />
            </div>
          ))}
        </div>
      )}

      <details className="help" open>
        <summary>Walkthrough: change authoritative data, then search again</summary>
        <ol className="steps">
          <li>Seed and project the synthetic data: <code>contextforge sandbox seed &amp;&amp; contextforge worker drain</code>.</li>
          <li>Issue a short-lived token per persona (shown once): <code>contextforge session issue --tenant acme-eng --principal bob --ttl 1800 --token-file data/local/tokens/bob.token</code>. Paste it into a session above. <code>contextforge sandbox matrix</code> prints who can read what.</li>
          <li>Search, then <b>Capture as “before”</b>.</li>
          <li>Change data with the CLI, e.g. <code>contextforge access member-remove --tenant acme-eng --group project-atlas --principal bob</code> (takes effect at the next request, no reindex) or <code>contextforge sandbox scenario acl-revoke apply</code> followed by <code>contextforge worker drain</code>.</li>
          <li>Search again and read the comparison. A narrowing is visible immediately; a widening appears only after the worker projects it. Search results are verified at one database snapshot: a change committed after it is seen by the next request.</li>
          <li>Revoke with <code>contextforge session revoke-principal --tenant acme-eng --principal bob</code> and search again: the session is rejected and its token is cleared here.</li>
        </ol>
        <p className="small">This page never runs commands and cannot mint, change or impersonate anything.</p>
      </details>
    </>
  );
}
