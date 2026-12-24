"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { getReady, getSources, searchPublic, type SearchParams } from "@/lib/client";
import { formatUtc } from "@/lib/format";
import { LIMITS, MODES, MODE_INFO, type Mode, type Unit } from "@/lib/limits";
import type { Ready, SearchResponse, SourcesResponse } from "@/lib/schemas";
import { useRequest } from "@/hooks/useRequest";
import { Banner, FailureBanner } from "./Banner";
import { SearchIcon } from "./Icons";
import { Inspector } from "./Inspector";
import { ResultCard } from "./ResultCard";

const EXAMPLES = ["dependency injection", "request validation", "vector search filter", "response_model", "k-NN index settings"];

type Submitted = Omit<SearchParams, "limit" | "offset"> & { limit: number };

function repoOptions(s: SourcesResponse | null): string[] {
  if (!s) return [];
  const out = new Set<string>();
  for (const x of s.sources) {
    const m = /^(?:github|gitdocs):(.+\/.+)$/.exec(x.source_key);
    if (m?.[1]) out.add(m[1]);
  }
  return [...out].sort();
}

export function SearchWorkspace() {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<Mode>("hybrid");
  const [unit, setUnit] = useState<Unit>("section");
  const [sourceType, setSourceType] = useState("");
  const [repo, setRepo] = useState("");
  const [state, setState] = useState("");
  const [allowDegraded, setAllowDegraded] = useState(false);
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const [sources, setSources] = useState<SourcesResponse | null>(null);
  const [ready, setReady] = useState<Ready | null>(null);
  const [sourcesFailed, setSourcesFailed] = useState(false);
  const last = useRef<Submitted | null>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const inspectTrigger = useRef<HTMLElement | null>(null);
  const req = useRequest<SearchResponse>();

  useEffect(() => {
    const c = new AbortController();
    void getSources(c.signal).then((r) => (r.ok ? setSources(r.data) : r.failure.kind === "aborted" ? undefined : setSourcesFailed(true)));
    void getReady(c.signal).then((r) => r.ok && setReady(r.data));
    return () => c.abort();
  }, []);

  useEffect(() => {
    const focusSearch = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        searchInput.current?.focus();
        searchInput.current?.select();
      }
    };
    window.addEventListener("keydown", focusSearch);
    return () => window.removeEventListener("keydown", focusSearch);
  }, []);

  const closeInspector = () => {
    setSelected(null);
    inspectTrigger.current?.focus();
  };

  const execute = useCallback(
    (p: Submitted, off: number) => {
      last.current = p;
      setOffset(off);
      setSelected(null);
      void req.run((signal) => searchPublic({ ...p, offset: off }, signal));
    },
    [req],
  );

  const current = (): Submitted => ({
    q: q.trim(),
    mode,
    unit,
    limit: LIMITS.pageSize,
    sourceType: sourceType || undefined,
    repo: repo || undefined,
    state: state || undefined,
    allowDegraded,
  });

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!q.trim()) return;
    execute(current(), 0);
  };
  const runExample = (text: string) => {
    setQ(text);
    execute({ ...current(), q: text }, 0);
  };

  const repos = useMemo(() => repoOptions(sources), [sources]);
  const docSources = sources?.sources.filter((s) => s.source_type === "doc_section") ?? [];
  // A documentation-only (public) profile reports no issue source: then there is nothing to filter.
  const hasIssues = !sources || sources.sources.some((s) => s.source_type === "github_issue");
  const sectionCount = docSources.reduce((n, s) => n + (typeof s.snapshot?.sections === "number" ? s.snapshot.sections : 0), 0);
  const response = req.state.status === "done" ? req.state.data : req.state.status === "loading" ? req.state.previous : undefined;
  const loading = req.state.status === "loading";
  const picked = response?.results.find((r) => r.record_id === selected) ?? null;
  const semanticDown = ready && ["vector", "hybrid"].some((k) => ready.capabilities[k] && !ready.capabilities[k].ok);
  const showHero = req.state.status === "idle";

  return (
    <div className={`search-workspace${showHero ? " landing" : " working"}`}>
      {!showHero ? <h1 className="sr-only">Search results</h1> : null}
      {showHero ? (
        <div className="hero">
          <h1>Find the right<br className="hero-break" /> engineering context.</h1>
          <p className="lede">
            {hasIssues ? "Search FastAPI and OpenSearch documentation and local public issue excerpts." : "Search FastAPI and OpenSearch documentation."} Every result is verified against its stored source, with ranking and provenance you can inspect.
          </p>
          {sources ? (
            <ul className="corpus" aria-label="Corpus">
              {sectionCount ? <li><b>{sectionCount.toLocaleString("en-US")}</b> documentation sections from <b>{docSources.length}</b> pinned snapshots</li> : null}
              {sources.sources.some((s) => s.source_type === "github_issue") ? <li>Public GitHub issues (local-only excerpts)</li> : null}
              <li>Snapshots, not a live view of upstream</li>
            </ul>
          ) : sourcesFailed ? (
            <p className="small">Source status is unavailable right now (the API may be down).</p>
          ) : null}
        </div>
      ) : null}

      <form onSubmit={onSubmit} role="search" aria-label="Search" className="search-console" noValidate>
        <div className="searchbar">
          <div className="search-input-wrap">
            <SearchIcon />
            <input
            ref={searchInput}
            type="search"
            name="q"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            maxLength={LIMITS.maxQueryChars}
            placeholder={hasIssues ? "Search the documentation and issues…" : "Search the documentation…"}
            aria-label="Search query"
            autoComplete="off"
            enterKeyHint="search"
            autoFocus
            aria-keyshortcuts="Control+K Meta+K"
          />
            <kbd className="shortcut" aria-hidden="true">⌘ K</kbd>
          </div>
          <button className="btn" type="submit" disabled={!q.trim()}>
            Search <span aria-hidden="true">→</span>
          </button>
        </div>
        <div className="controls search-controls">
          <fieldset className="mode-field">
            <legend>Retrieval mode</legend>
            <div className="seg" role="radiogroup" aria-label="Retrieval mode">
              {MODES.map((m) => (
                <label key={m}>
                  <input type="radio" name="mode" value={m} checked={mode === m} onChange={() => setMode(m)} />
                  <span>{MODE_INFO[m].label}</span>
                </label>
              ))}
            </div>
            <p className="hint">{MODE_INFO[mode].definition}</p>
          </fieldset>
          <fieldset className="granularity-field">
            <legend>Granularity</legend>
            <div className="seg" role="radiogroup" aria-label="Granularity">
              {(["section", "document"] as const).map((u) => (
                <label key={u}>
                  <input type="radio" name="unit" value={u} checked={unit === u} onChange={() => setUnit(u)} />
                  <span>{u === "section" ? "Sections" : "Documents"}</span>
                </label>
              ))}
            </div>
            <p className="hint">{unit === "section" ? "Individual passages." : "Best section per document."}</p>
          </fieldset>
          <div className="field">
            <label htmlFor="f-type">Source type</label>
            <select id="f-type" value={sourceType} onChange={(e) => setSourceType(e.target.value)}>
              <option value="">All sources</option>
              <option value="doc_section">Documentation</option>
              {hasIssues ? <option value="github_issue">Issues (local-only)</option> : null}
            </select>
          </div>
          <div className="field">
            <label htmlFor="f-repo">Repository</label>
            <select id="f-repo" value={repo} onChange={(e) => setRepo(e.target.value)}>
              <option value="">Any repository</option>
              {repos.map((r) => <option key={r} value={r}>{r}</option>)}
            </select>
          </div>
          {hasIssues ? (
          <div className="field">
            <label htmlFor="f-state">Issue state</label>
            <select id="f-state" value={state} onChange={(e) => setState(e.target.value)} disabled={sourceType === "doc_section"}>
              <option value="">Any</option>
              <option value="open">Open</option>
              <option value="closed">Closed</option>
            </select>
          </div>
          ) : null}
          <label className="check fallback-field">
            <input type="checkbox" checked={allowDegraded} onChange={(e) => setAllowDegraded(e.target.checked)} />
            <span>Fall back to keyword if semantic retrieval is unavailable (labelled).</span>
          </label>
        </div>
        {showHero ? (
          <div className="chips">
            <span className="lead">Try a real query:</span>
            {EXAMPLES.map((x) => <button key={x} type="button" className="chip" onClick={() => runExample(x)}>{x}</button>)}
          </div>
        ) : null}
      </form>

      {semanticDown ? <Banner tone="warn" title="Semantic modes are not ready">The readiness check reports the vector index or model as unavailable; Keyword mode still works.</Banner> : null}

      <div className={`layout${picked && response ? " with-aside" : ""}`} aria-live="polite" aria-busy={loading}>
        <section aria-label="Results">
          <h2 className="sr-only">Results</h2>
          {req.state.status === "error" ? <FailureBanner failure={req.state.failure} onRetry={() => last.current && execute(last.current, offset)} /> : null}
          {loading && !response ? <div className="results" aria-label="Loading results">{[0, 1, 2].map((i) => <div key={i} className="skeleton" />)}</div> : null}
          {response ? (
            <>
              <div className="summary">
                <span>Results {response.offset + (response.count ? 1 : 0)}–{response.offset + response.count}</span>
                <span className="badge ok">{MODE_INFO[response.mode_requested].short} · served as {response.retrieval.replace("_", " ")}</span>
                <span>Verified {formatUtc(response.verification.verified_at, true)}</span>
                {response.results_bounded ? <span className="badge" title="Verified candidates alone filled a retrieval window">window full</span> : null}
              </div>
              {response.degraded ? (
                <Banner tone="warn" title="Labelled keyword results">
                  <p>
                    {MODE_INFO[response.degraded.requested as Mode]?.label ?? response.degraded.requested} search was unavailable ({response.degraded.reason}). You opted in to a fallback, so these are keyword results; they are not semantic results.
                  </p>
                </Banner>
              ) : null}
              {response.count === 0 ? (
                <div className="empty">
                  <h3>No verified results in the candidate window</h3>
                  <p>Nothing in the window matched this query with these filters. That does not prove the topic is absent: try other words, Semantic or Hybrid mode, or fewer filters.</p>
                </div>
              ) : (
                <ul className={`results${loading ? " stale" : ""}`}>
                  {response.results.map((r) => (
                    <ResultCard key={r.record_id} r={r} selected={selected === r.record_id} onInspect={(e) => {
                      if (selected === r.record_id) closeInspector();
                      else { inspectTrigger.current = e.currentTarget; setSelected(r.record_id); }
                    }} />
                  ))}
                </ul>
              )}
              <div className="pager">
                <button className="btn sm secondary" type="button" disabled={loading || response.offset === 0} onClick={() => last.current && execute(last.current, Math.max(0, response.offset - response.limit))}>
                  ← Previous
                </button>
                <button className="btn sm secondary" type="button" disabled={loading || !response.has_more || response.offset + response.limit >= LIMITS.maxWindow} onClick={() => last.current && execute(last.current, response.offset + response.limit)}>
                  Next →
                </button>
                <span className="small">
                  Page {Math.floor(response.offset / response.limit) + 1} · there is no global match count.
                  {response.has_more && response.offset + response.limit >= LIMITS.maxWindow ? " The API's result window ends here." : ""}
                </span>
              </div>
              <p className="small">
                Results are drawn from a bounded candidate window (up to {LIMITS.maxWindow} per retrieval arm). Even when it is not full, hidden or stale candidates can occupy slots, so more relevant documents may exist outside what is shown.
              </p>
              <p className="small">{response.content_notice}</p>
            </>
          ) : null}
        </section>
        {picked && response ? <Inspector result={picked} response={response} onClose={closeInspector} /> : null}
      </div>
    </div>
  );
}
