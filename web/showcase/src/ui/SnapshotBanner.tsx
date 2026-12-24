import type { Info } from "../engine/core.ts";
import { formatUtc, repoLabel } from "../lib";
import { InfoIcon } from "../../../src/components/Icons";

export function SnapshotBanner({ info, engineMode }: { info: Info | null; engineMode: "worker" | "main-thread" | null }) {
  const m = info?.manifest;
  return (
    <section className="banner info snapshot-banner" aria-label="About this search mode">
      <InfoIcon />
      <div>
        <strong className="banner-title">Snapshot search{m ? ` · ${m.version}` : ""}</strong>
        {m ? (
          <p data-testid="snapshot-facts">
            {m.counts.sections.toLocaleString("en-US")} documentation sections from {m.counts.documents} pages ·{" "}
            {m.sources.map((s, i) => (
              <span key={s.repo}>{i ? " + " : ""}{repoLabel(s.repo)} at <code>{s.commit.slice(0, 7)}</code> ({formatUtc(s.commit_time)})</span>
            ))}{" "}
            · index built {formatUtc(m.built_at)}
          </p>
        ) : (
          <p>Real ranking over a fixed snapshot of FastAPI and OpenSearch documentation.</p>
        )}
        <details>
          <summary>What “snapshot” means here</summary>
          <ul className="steps">
            <li>Every query is ranked <b>live in your browser</b> (BM25F over a prebuilt index){engineMode === "main-thread" ? "; this browser cannot use a Web Worker, so ranking runs on the main thread" : engineMode === "worker" ? ", off the UI thread in a Web Worker" : ""}. Nothing you type is sent anywhere.</li>
            <li>The documentation is a <b>fixed point-in-time copy</b>. It does not update when the upstream projects change.</li>
            <li>There is <b>no database, no permission check and no live service</b> behind this page, and semantic/hybrid search is not available in this mode.</li>
            <li>The full system (verified retrieval, Context API, semantic and hybrid ranking) runs locally; see the <a href="#/evidence">Evidence</a> page.</li>
          </ul>
        </details>
      </div>
    </section>
  );
}
