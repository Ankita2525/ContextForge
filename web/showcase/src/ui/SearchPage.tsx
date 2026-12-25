import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { SearchResponse } from "../engine/core.ts";
import { useEngine } from "../engine-context";
import { useMediaQuery } from "../hooks";
import { FEATURED_QUERIES, hashFor, repoLabel } from "../lib";
import { HomePaths } from "./HomePaths";
import { Inspector } from "./Inspector";
import { LiveExamples } from "./LiveExamples";
import { ResultCard } from "./ResultCard";
import { FilterIcon } from "./icons";
import { AlertIcon, SearchIcon } from "../../../src/components/Icons";

const IDENTIFIER_EXAMPLE = "response_model_exclude_unset";
const PAGE = 10;
const MAX = 50;

type Committed = { q: string; source: string; area: string };

/** `base` is the route this page lives on: the home page (`#/?q=`) or the stable search route (`#/search?q=`). */
export function SearchPage({ params, base = "search" }: { params: URLSearchParams; base?: "search" | "explore" }) {
  const { engine, info } = useEngine();
  const m = info.manifest;
  const fromUrl: Committed = { q: params.get("q") ?? "", source: params.get("source") ?? "", area: params.get("area") ?? "" };
  const [text, setText] = useState(fromUrl.q);
  const [c, setC] = useState<Committed>(fromUrl);
  const [shown, setShown] = useState(PAGE);
  const [res, setRes] = useState<{ data: SearchResponse; roundTripMs: number; query: string; key: string } | null>(null);
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const [inspect, setInspect] = useState<string | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(!!(fromUrl.source || fromUrl.area));
  const input = useRef<HTMLInputElement>(null);
  const sheet = useMediaQuery("(max-width: 1099px)");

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
    const h = hashFor(base, { q: next.q.trim() || undefined, source: next.source || undefined, area: next.area || undefined });
    lastUrlKey.current = `${next.q.trim()}\u0000${next.source}\u0000${next.area}`;
    // replaceState does not emit hashchange. Keep App's route state in sync so
    // clicking Home after a query always clears the search, even from #/.
    if (window.location.hash !== h) {
      window.history.replaceState(null, "", h);
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    }
  }, [base]);

  const run = useCallback((query: string) => {
    setText(query);
    commit({ q: query, source: "", area: "" });
    input.current?.focus();
  }, [commit]);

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
  const landing = !active;
  const previousActive = useRef(active);
  useEffect(() => {
    if (previousActive.current !== active) window.scrollTo(0, 0);
    previousActive.current = active;
  }, [active]);
  const key = `${c.q.trim()}\u0000${c.source}\u0000${c.area}\u0000${shown}`;
  const failed = active && failedKey === key;
  const view = active && !failed && res?.key === key ? res : null;
  const busy = active && !failed && !view;
  const selectedHit = view?.data.hits.find((h) => h.sid === inspect) ?? null;
  const total = view?.data.total ?? 0;
  const canMore = !!view && view.data.hits.length >= shown && shown < Math.min(MAX, total);
  const status = busy ? "Searching snapshot…" : !view ? "" : total === 0 ? `No results for ${view.query}` : `${total} matching sections for ${view.query}`;
  const sourceNames = m.sources.map((s) => repoLabel(s.repo)).join(" and ");

  const closeInspector = useCallback(() => {
    const sid = inspect;
    setInspect(null);
    if (!sid) return;
    requestAnimationFrame(() => {
      for (const card of document.querySelectorAll<HTMLElement>("[data-sid]")) {
        if (card.dataset.sid === sid) { card.querySelector<HTMLElement>(".inspect-btn")?.focus(); break; }
      }
    });
  }, [inspect]);

  return (
    <>
      <div className={landing ? "home" : "results-page"}>
        {landing ? (
          <section className="hero" aria-labelledby="h1">
            <h1 id="h1">Find the right <span className="hero-emphasis">engineering knowledge.</span></h1>
            <p className="hero-lede">Search real FastAPI and OpenSearch documentation, see why each result ranks where it does, and go straight to the source. ContextForge is a retrieval system for engineers and AI applications; this page is its public demo.</p>
          </section>
        ) : <h1 id="h1" className="sr-only">Search documentation</h1>}

        <form className="search-form" role="search" aria-label="Search the documentation" onSubmit={(e) => { e.preventDefault(); commit({ ...c, q: text }); }}>
          <div className="searchbar">
            <label className="search-input-wrap">
              <SearchIcon />
              <span className="sr-only">Search query</span>
              <input
                ref={input} type="search" name="q" value={text} autoComplete="off" spellCheck={false} maxLength={500}
                placeholder="Search, e.g. CORS preflight request"
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Escape" && text) { setText(""); commit({ ...c, q: "" }); } }}
              />
              <kbd className="shortcut" aria-hidden="true">/</kbd>
            </label>
            <button type="submit" className="btn" aria-label="Search"><span>Search</span><SearchIcon /></button>
          </div>
          <div className="search-meta">
            <p className="search-scope">Searching {m.counts.sections.toLocaleString("en-US")} sections of {sourceNames}. This is a fixed snapshot, not live upstream data.</p>
            {landing ? (
              <button className="filter-toggle" type="button" aria-expanded={filtersOpen} aria-controls="search-filters" onClick={() => setFiltersOpen((open) => !open)}>
                <FilterIcon />{filtersOpen ? "Hide filters" : "Filters"}{c.source || c.area ? " (active)" : ""}
              </button>
            ) : null}
          </div>
          <div id="search-filters" hidden={landing && !filtersOpen} className="filters">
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
          </div>
        </form>
      </div>

      <p className="sr-only" role="status" aria-live="polite" data-testid="live-status">{status}</p>

      {busy ? <p className="small" aria-hidden="true">Searching snapshot…</p> : null}

      {failed ? (
        <div className="banner danger" role="alert"><AlertIcon /><div><strong className="banner-title">Search failed</strong><p>The in-browser search engine returned an error. Reload the page; no other data is substituted.</p></div></div>
      ) : null}

      {landing ? (
        <>
          <LiveExamples examples={FEATURED_QUERIES} onOpen={run} />
          <HomePaths />
        </>
      ) : null}

      {view ? (
        <div className={`results-layout${selectedHit && !sheet ? " has-inspector" : ""}`}>
          <section aria-labelledby="results-h" aria-busy={busy}>
            <h2 id="results-h" className="sr-only">Results</h2>
            <div className="summary" data-testid="summary">
              <span>{total === 0 ? "No matching sections" : `${total.toLocaleString("en-US")} matching section${total === 1 ? "" : "s"}`}</span>
              <span>{view.data.ms < 0.1 ? "<0.1" : view.data.ms.toFixed(1)} ms ranking · {view.roundTripMs.toFixed(0)} ms total</span>
              <details className="query-terms"><summary>Query terms</summary><div>{view.data.known.map((t) => <code key={t} className="term">{t}</code>)}{view.data.unknown.map((t) => <code key={t} className="term absent" title="appears in no section of this snapshot">{t}</code>)}</div>{view.data.unknown.length > 0 && total > 0 ? <p className="small">Struck-through terms appear nowhere in this snapshot and were ignored.</p> : null}</details>
            </div>
            <p className="rank-note small">Keyword ranking (BM25F) over a fixed snapshot. Semantic and hybrid ranking need a model and a service, so they run in the full local system only. <a href={hashFor("architecture")}>How it works</a></p>
            {total === 0 ? (
              <div className="empty" data-testid="no-results">
                <h3>No section matches</h3>
                <p>{view.data.terms.length === 0 ? "Your query has only very common words (like “the” or “of”), which are ignored." : "None of the analysed terms occur in the selected part of this snapshot."}</p>
                <p className="small">This snapshot covers a fixed set of pages from {m.sources.map((x) => x.site_name).join(" and ")} only. Try fewer or different words, remove a filter, or search for an identifier such as <button type="button" className="chip" onClick={() => run(IDENTIFIER_EXAMPLE)}>{IDENTIFIER_EXAMPLE}</button>.</p>
                <p className="chips" aria-label="Example queries">{FEATURED_QUERIES.map((q) => <button key={q} type="button" className="chip" onClick={() => run(q)}>{q}</button>)}</p>
              </div>
            ) : (
              <ol className={`results${busy ? " stale" : ""}`}>
                {view.data.hits.map((h) => (
                  <ResultCard key={h.sid} hit={h} manifest={m} knownTerms={view.data.known.length} selected={inspect === h.sid} onInspect={() => (inspect === h.sid ? closeInspector() : setInspect(h.sid))} />
                ))}
              </ol>
            )}
            {canMore ? (
              <div className="pager"><button type="button" className="btn secondary" onClick={() => setShown((n) => Math.min(MAX, n + PAGE))}>Show more</button><span className="small">showing {view.data.hits.length} of {total}</span></div>
            ) : total > view.data.hits.length ? (
              <p className="small">Showing the top {view.data.hits.length} of {total} matching sections. Refine the query or add a filter to narrow it.</p>
            ) : null}
          </section>
          {selectedHit ? <Inspector key={`${selectedHit.sid}|${view.query}`} hit={selectedHit} query={view.query} unknown={view.data.unknown} sheet={sheet} onClose={closeInspector} /> : null}
        </div>
      ) : null}
    </>
  );
}
