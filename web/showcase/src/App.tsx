import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { type Engine, createEngine } from "./engine/client.ts";
import { ArtifactError, type ErrorCode } from "./engine/artifact.ts";
import type { Info, LoadStage } from "./engine/core.ts";
import { EngineContext } from "./engine-context";
import { PAGE_TITLE, type Page, hashFor, parseHash } from "./lib";
import { EvidencePage } from "./ui/EvidencePage";
import { EvidenceSummary } from "./ui/EvidenceSummary";
import { NoticesPage } from "./ui/NoticesPage";
import { SearchPage } from "./ui/SearchPage";
import { ThemeToggle } from "./ui/ThemeToggle";
import { SnapshotBanner } from "./ui/SnapshotBanner";
import { GitHubIcon } from "./ui/icons";
import { AlertIcon } from "../../src/components/Icons";

type State =
  | { status: "loading"; stage: LoadStage | "start" }
  | { status: "ready"; engine: Engine; info: Info }
  | { status: "error"; code: ErrorCode; message: string };

const ERROR_TEXT: Record<ErrorCode, string> = {
  missing: "The snapshot data could not be downloaded. Check your connection and try again.",
  corrupt: "The snapshot data failed its integrity checks, so it was not used. No results are shown rather than unverified ones.",
  integrity_unavailable: "This browser context cannot verify file integrity (it needs HTTPS or localhost), so the snapshot was not used.",
  unsupported: "This snapshot was built for a different version of the app.",
};

const SOURCE_REPO = "https://github.com/Ankita2525/ContextForge";

export function dataBase(): string {
  return new URL("data/", document.baseURI).toString();
}

export function useHash(): string {
  const [h, setH] = useState(() => window.location.hash);
  useEffect(() => {
    const on = () => setH(window.location.hash);
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return h;
}

const STAGE_TEXT: Record<LoadStage | "start", string> = {
  start: "Starting", manifest: "Reading the snapshot manifest", docs: "Downloading documentation sections and index",
  index: "Downloading the index", notices: "Downloading notices", verify: "Verifying integrity and schema", build: "Building the in-memory index", ready: "Ready",
};

// Three destinations; the evidence pages share a secondary navigation of their own.
const NAV: Array<{ page: Page; label: string; match: Page[] }> = [
  { page: "search", label: "Search", match: ["search", "explore"] },
  { page: "architecture", label: "Architecture", match: ["architecture"] },
  { page: "workspace", label: "Evidence", match: ["workspace", "ranking", "reliability", "sources", "evidence"] },
];

export function App() {
  const [state, setState] = useState<State>({ status: "loading", stage: "start" });
  const [attempt, setAttempt] = useState(0);
  const hash = useHash();
  const route = useMemo(() => parseHash(hash), [hash]);
  const previousPage = useRef(route.page);
  useEffect(() => {
    document.title = PAGE_TITLE[route.page];
    if (previousPage.current === route.page) return;
    previousPage.current = route.page;
    document.getElementById("main")?.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }, [route.page]);

  useEffect(() => {
    let cancelled = false;
    const engine = createEngine(dataBase());
    engine
      .init((stage) => !cancelled && setState({ status: "loading", stage }))
      .then((info) => !cancelled && setState({ status: "ready", engine, info }))
      .catch((e: unknown) => {
        if (cancelled) return;
        const code = e instanceof ArtifactError ? e.code : "corrupt";
        setState({ status: "error", code, message: ERROR_TEXT[code] });
      });
    return () => { cancelled = true; engine.dispose(); };
  }, [attempt]);

  const retry = useCallback(() => {
    setState({ status: "loading", stage: "start" });
    setAttempt((n) => n + 1);
  }, []);

  return (
    <>
      <a className="skip" href="#main">Skip to content</a>
      <header className="topbar">
        <div className="shell">
          <a className="brand" href={hashFor("search")}><span className="brand-mark" aria-hidden="true">CF</span><span className="brand-name">Context<span>Forge</span></span></a>
          <span className="demo-pill" title="Ranking runs in this browser over a fixed snapshot">Public demo</span>
          <nav className="nav" aria-label="Primary">
            {NAV.map(({ page, label, match }) => (
              <a key={page} href={hashFor(page)} aria-current={match.includes(route.page) ? "page" : undefined}>{label}</a>
            ))}
          </nav>
          <div className="topbar-tools">
            <a className="repo-link" href={SOURCE_REPO} target="_blank" rel="noopener noreferrer"><GitHubIcon /><span className="repo-label">GitHub</span><span className="sr-only"> (opens in a new tab)</span></a>
            <ThemeToggle />
          </div>
        </div>
      </header>
      <main id="main" className={`shell page page-${route.page}`} tabIndex={-1}>
        {state.status === "loading" ? (
          <div role="status" aria-live="polite" className="load-state">
            <div className="skeleton" /><p className="small">{STAGE_TEXT[state.stage]}…</p>
          </div>
        ) : null}
        {state.status === "error" ? (
          <div className="banner danger" role="alert">
            <AlertIcon />
            <div>
              <strong className="banner-title">Snapshot unavailable</strong>
              <p>{state.message}</p>
              <p className="small">Nothing else is substituted: this page never falls back to other data.</p>
              <button type="button" className="btn sm secondary" onClick={retry}>Try again</button>
            </div>
          </div>
        ) : null}
        {state.status === "ready" ? (
          <EngineContext.Provider value={{ engine: state.engine, info: state.info }}>
            {route.page === "search" || route.page === "explore" ? <SearchPage key={route.page} params={route.params} base={route.page} /> : null}
            {route.page === "workspace" ? <EvidenceSummary /> : null}
            {route.page === "evidence" ? <EvidencePage /> : null}
            {route.page === "architecture" ? <EvidencePage view="architecture" /> : null}
            {route.page === "ranking" || route.page === "sources" || route.page === "reliability" ? <EvidencePage key={route.page} view={route.page} /> : null}
            {route.page === "notices" ? <NoticesPage /> : null}
          </EngineContext.Provider>
        ) : null}
        {state.status === "ready" ? <SnapshotBanner info={state.info} engineMode={state.engine.mode} /> : null}
        {state.status !== "ready" && route.page !== "search" ? (
          <p className="small">The {route.page} page needs the snapshot to load first.</p>
        ) : null}
      </main>
      <footer className="foot">
        <div className="shell footer-row">
          <p className="footer-note"><strong>ContextForge</strong> · Public demo: browser keyword search over a fixed snapshot. No live upstream fetch, database verification or hosted backend. Documentation belongs to its upstream projects.</p>
          <nav aria-label="Footer" className="footer-links">
            <a href={SOURCE_REPO} target="_blank" rel="noopener noreferrer">Source code<span className="sr-only"> (opens in a new tab)</span></a>
            <a href={hashFor("notices")}>Notices</a>
          </nav>
        </div>
      </footer>
    </>
  );
}
