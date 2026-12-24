import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { SearchResponse } from "../engine/core.ts";
import { useEngine } from "../engine-context";
import { hashFor, repoLabel } from "../lib";
import { Inspector } from "./Inspector";
import { ResultCard } from "./ResultCard";
import { AlertIcon, SearchIcon } from "../../../src/components/Icons";

// Starting points only: choosing one fills the box and runs a REAL search like any other text.
const EXAMPLES = [
  "response_model_exclude_unset",
  "how do I run background tasks",
  "CORS preflight request",
  "dependency with yield",
  "efficient k-NN filtering",
  "hybrid search normalization",
];
const PAGE = 10;
const MAX = 50;

type Committed = { q: string; source: string; area: string };

export function SearchPage({ params }: { params: URLSearchParams }) {
  const { engine, info } = useEngine();
  const m = info.manifest;
  const fromUrl: Committed = { q: params.get("q") ?? "", source: params.get("source") ?? "", area: params.get("area") ?? "" };
  const [text, setText] = useState(fromUrl.q);
  const [c, setC] = useState<Committed>(fromUrl);
  const [shown, setShown] = useState(PAGE);
  const [res, setRes] = useState<{ data: SearchResponse; roundTripMs: number; query: string; key: string } | null>(null);
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const [inspect, setInspect] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  // follow external navigation (back/forward, nav links) when the URL's query actually changes
  const urlKey = `${fromUrl.q}\u0000${fromUrl.source}\u0000${fromUrl.area}`;
  const lastUrlKey = useRef(urlKey);
  useEffect(() => {
    if (lastUrlKey.current === urlKey) return;
    lastUrlKey.current = urlKey;
    setText(fromUrl.q);
    setC(fromUrl);
    setShown(PAGE);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlKey]);

  const commit = useCallback((next: Committed) => {
    setC(next);
    setShown(PAGE);
    setInspect(null);
    const h = hashFor("search", { q: next.q.trim() || undefined, source: next.source || undefined, area: next.area || undefined });
    lastUrlKey.current = `${next.q.trim()}\u0000${next.source}\u0000${next.area}`;
    window.history.replaceState(null, "", h);
  }, []);

  // type-ahead: re-rank 160 ms after the last keystroke
  useEffect(() => {
    if (text === c.q) return;
    const t = setTimeout(() => commit({ ...c, q: text }), 160);
    return () => clearTimeout(t);
  }, [text, c, commit]);

  useEffect(() => {
    const query = c.q.trim();
    if (!query) return; // the previous effect cleanup invalidates any in-flight request
    let cancelled = false;
    const t0 = performance.now();
    const key = `${query}\u0000${c.source}\u0000${c.area}\u0000${shown}`;
    engine
      .search({ query, repos: c.source ? [c.source] : undefined, areas: c.area ? [c.area] : undefined, limit: shown })
      .then((data) => { if (!cancelled) { setRes({ data, roundTripMs: performance.now() - t0, query, key }); setFailedKey(null); } })
      .catch(() => { if (!cancelled) { setRes(null); setFailedKey(key); } });
    return () => { cancelled = true; };
  }, [engine, c, shown]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      const typing = el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);
      if (e.key === "/" && !typing && !e.metaKey && !e.ctrlKey && !e.altKey) { e.preventDefault(); input.current?.focus(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const areas = useMemo(() => m.areas.filter((a) => !c.source || a.repo === c.source), [m.areas, c.source]);
  const active = c.q.trim() !== "";
  const key = `${c.q.trim()}\u0000${c.source}\u0000${c.area}\u0000${shown}`;
  const failed = active && failedKey === key;
  const view = active && !failed && res?.key === key ? res : null;
  const busy = active && !failed && !view;
  const selectedHit = view?.data.hits.find((h) => h.sid === inspect) ?? null;
  const total = view?.data.total ?? 0;
  const canMore = !!view && view.data.hits.length >= shown && shown < Math.min(MAX, total);
  const status = busy ? "Searching snapshot…" : !view ? "" : total === 0 ? `No results for ${view.query}` : `${total} matching sections for ${view.query}`;

  return (
    <>
      <section className="hero page-intro" aria-labelledby="h1">
        <h1 id="h1">Search real engineering documentation</h1>
        <p className="lede">Type anything. Every query is analysed and BM25-ranked in your browser over FastAPI and OpenSearch documentation, with the ranking math one click away.</p>
      </section>

      <form className="search-console" role="search" onSubmit={(e) => { e.preventDefault(); commit({ ...c, q: text }); }}>
        <div className="searchbar">
          <label className="search-input-wrap">
            <SearchIcon />
            <span className="sr-only">Search query</span>
            <input
              ref={input} type="search" name="q" value={text} autoComplete="off" spellCheck={false} maxLength={500}
              placeholder="e.g. response_model_exclude_unset, or: how do I run background tasks"
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Escape" && text) { setText(""); commit({ ...c, q: "" }); } }}
            />
            <kbd className="shortcut" aria-hidden="true">/</kbd>
          </label>
          <button type="submit" className="btn"><span>Search</span><SearchIcon /></button>
        </div>
        <div className="controls search-controls">
          <div className="field">
            <label htmlFor="f-source">Source</label>
            <select id="f-source" value={c.source} onChange={(e) => commit({ ...c, q: text, source: e.target.value, area: "" })}>
              <option value="">All sources</option>
              {m.sources.map((s) => <option key={s.repo} value={s.repo}>{repoLabel(s.repo)}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="f-area">Section of the docs</label>
            <select id="f-area" value={c.area} onChange={(e) => commit({ ...c, q: text, area: e.target.value })}>
              <option value="">All sections</option>
              {areas.map((a) => <option key={`${a.repo}/${a.area}`} value={`${a.repo}/${a.area}`}>{c.source ? "" : `${repoLabel(a.repo)} · `}{a.area} ({a.sections})</option>)}
            </select>
          </div>
          <div className="field mode-field">
            <span className="field-label">Ranking mode</span>
            <p className="mode-static"><b>Keyword (BM25F)</b> <span className="badge">snapshot</span></p>
            <p className="hint">Semantic and hybrid ranking need a model and a service; they run in the full local stack, not in this static snapshot.</p>
          </div>
        </div>
        <div className="chips" aria-label="Example queries">
          <span className="lead">Try:</span>
          {EXAMPLES.map((e) => (
            <button key={e} type="button" className="chip" onClick={() => { setText(e); commit({ ...c, q: e }); input.current?.focus(); }}>{e}</button>
          ))}
        </div>
      </form>

      <p className="sr-only" role="status" aria-live="polite" data-testid="live-status">{status}</p>

      {busy ? <p className="small" aria-hidden="true">Searching snapshot…</p> : null}

      {failed ? (
        <div className="banner danger" role="alert"><AlertIcon /><div><strong className="banner-title">Search failed</strong><p>The in-browser search engine returned an error. Reload the page; no other data is substituted.</p></div></div>
      ) : null}

      {!c.q.trim() ? (
        <section className="empty start" aria-label="What you can search">
          <h2>What is in this snapshot</h2>
          <p>{m.counts.sections.toLocaleString("en-US")} sections of {m.counts.documents} documentation pages. Searching “{EXAMPLES[0]}” or a plain question both work; results show where each excerpt comes from and why it ranked.</p>
          <ul className="coverage">
            {m.areas.map((a) => <li key={`${a.repo}/${a.area}`}><b>{repoLabel(a.repo)}</b> · {a.area} <span className="small">({a.sections} sections)</span></li>)}
          </ul>
        </section>
      ) : null}

      {view ? (
        <div className={`layout${selectedHit ? " with-aside" : ""}`}>
          <section aria-labelledby="results-h" aria-busy={busy}>
            <h2 id="results-h" className="sr-only">Results</h2>
            <div className="summary" data-testid="summary">
              <span>{total === 0 ? "No matching sections" : `${total.toLocaleString("en-US")} matching section${total === 1 ? "" : "s"}`}</span>
              <span>{view.data.ms < 0.1 ? "<0.1" : view.data.ms.toFixed(1)} ms ranking · {view.roundTripMs.toFixed(0)} ms incl. {engine.mode === "worker" ? "worker" : "main-thread"} call</span>
              <span>terms: {view.data.known.map((t) => <code key={t} className="term">{t}</code>)}{view.data.unknown.map((t) => <code key={t} className="term absent" title="appears in no section of this snapshot">{t}</code>)}</span>
            </div>
            {view.data.unknown.length > 0 && total > 0 ? (
              <p className="small">Struck-through terms appear nowhere in this snapshot and were ignored.</p>
            ) : null}
            {total === 0 ? (
              <div className="empty" data-testid="no-results">
                <h2>No section matches</h2>
                <p>{view.data.terms.length === 0 ? "Your query has only very common words (like “the” or “of”), which are ignored." : "None of the analysed terms occur in the selected part of this snapshot."}</p>
                <p className="small">This snapshot covers a fixed set of pages from {m.sources.map((x) => x.site_name).join(" and ")} only. Try fewer or different words, remove a filter, or search for an identifier such as <button type="button" className="chip" onClick={() => { setText(EXAMPLES[0] as string); commit({ q: EXAMPLES[0] as string, source: "", area: "" }); }}>{EXAMPLES[0]}</button>.</p>
              </div>
            ) : (
              <ol className={`results${busy ? " stale" : ""}`}>
                {view.data.hits.map((h) => (
                  <ResultCard key={h.sid} hit={h} manifest={m} knownTerms={view.data.known.length} selected={inspect === h.sid} onInspect={() => setInspect(inspect === h.sid ? null : h.sid)} />
                ))}
              </ol>
            )}
            {canMore ? (
              <div className="pager"><button type="button" className="btn secondary" onClick={() => setShown((n) => Math.min(MAX, n + PAGE))}>Show more</button><span className="small">showing {view.data.hits.length} of {total}</span></div>
            ) : total > view.data.hits.length ? (
              <p className="small">Showing the top {view.data.hits.length} of {total} matching sections. Refine the query or add a filter to narrow it.</p>
            ) : null}
          </section>
          {selectedHit ? <Inspector key={`${selectedHit.sid}|${view.query}`} hit={selectedHit} query={view.query} unknown={view.data.unknown} onClose={() => setInspect(null)} /> : null}
        </div>
      ) : null}
    </>
  );
}
