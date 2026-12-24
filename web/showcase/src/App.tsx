import { useCallback, useEffect, useMemo, useState } from "react";
import { type Engine, createEngine } from "./engine/client.ts";
import { ArtifactError, type ErrorCode } from "./engine/artifact.ts";
import type { Info, LoadStage } from "./engine/core.ts";
import { EngineContext } from "./engine-context";
import { type Page, hashFor, parseHash } from "./lib";
import { EvidencePage } from "./ui/EvidencePage";
import { NoticesPage } from "./ui/NoticesPage";
import { SearchPage } from "./ui/SearchPage";
import { ThemeToggle } from "./ui/ThemeToggle";
import { SnapshotBanner } from "./ui/SnapshotBanner";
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

export function App() {
  const [state, setState] = useState<State>({ status: "loading", stage: "start" });
  const [attempt, setAttempt] = useState(0);
  const hash = useHash();
  const route = useMemo(() => parseHash(hash), [hash]);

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
  const nav: Array<[Page, string]> = [["search", "Search"], ["evidence", "Evidence"], ["notices", "Notices"]];

  return (
    <>
      <a className="skip" href="#main">Skip to content</a>
      <header className="topbar">
        <div className="shell">
          <a className="brand" href={hashFor("search")}><span className="brand-mark" aria-hidden="true">CF</span><span className="brand-name">Context<span>Forge</span></span></a>
          <nav className="nav" aria-label="Primary">
            {nav.map(([p, label]) => (
              <a key={p} href={hashFor(p)} aria-current={route.page === p ? "page" : undefined}>{label}</a>
            ))}
          </nav>
          <span className="local-indicator mode-chip" title="Ranking runs in this browser over a fixed snapshot"><span aria-hidden="true" /> Snapshot search</span>
          <ThemeToggle />
        </div>
      </header>
      <main id="main" className="shell" tabIndex={-1}>
        <SnapshotBanner info={state.status === "ready" ? state.info : null} engineMode={state.status === "ready" ? state.engine.mode : null} />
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
            {route.page === "search" ? <SearchPage params={route.params} /> : null}
            {route.page === "evidence" ? <EvidencePage /> : null}
            {route.page === "notices" ? <NoticesPage /> : null}
          </EngineContext.Provider>
        ) : null}
        {state.status !== "ready" && route.page !== "search" ? (
          <p className="small">The {route.page} page needs the snapshot to load first.</p>
        ) : null}
      </main>
      <footer className="foot">
        <div className="shell">
          Snapshot search · ranking is computed in your browser over a fixed, versioned snapshot. It is not live upstream search, not
          verified against a database at query time, and not a hosted service. Documentation excerpts belong to their upstream
          projects (see <a href={hashFor("notices")}>Notices</a>); no affiliation is implied.
        </div>
      </footer>
    </>
  );
}
