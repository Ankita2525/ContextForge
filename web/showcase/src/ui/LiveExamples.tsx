import { useEffect, useState } from "react";
import type { SearchResponse } from "../engine/core.ts";
import { useEngine } from "../engine-context";
import { repoLabel } from "../lib";
import { ArrowRightIcon } from "./icons";
import { Segments } from "./Segments";
import { SourceLink } from "./SourceLink";

type Outcome = { query: string; data: SearchResponse } | { query: string; failed: true };

/** Real results on the home page: choosing a question runs the actual in-browser engine (top 3 only).
 * Nothing here is stored or canned; if the engine fails, the panel says so and shows nothing else. */
export function LiveExamples({ examples, onOpen }: { examples: readonly string[]; onOpen: (query: string) => void }) {
  const { engine } = useEngine();
  const [selected, setSelected] = useState(0);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const query = examples[selected] ?? "";

  useEffect(() => {
    if (!query) return;
    let cancelled = false;
    engine
      .search({ query, limit: 3 })
      .then((data) => { if (!cancelled) setOutcome({ query, data }); })
      .catch(() => { if (!cancelled) setOutcome({ query, failed: true }); });
    return () => { cancelled = true; };
  }, [engine, query]);

  const current = outcome && outcome.query === query ? outcome : null;
  return (
    <section className="try" aria-labelledby="try-h">
      <div className="section-head">
        <h2 id="try-h">See it work</h2>
        <p>Pick a question. Each one runs a real search in your browser, or type your own above.</p>
      </div>
      <div className="example-picker" role="group" aria-label="Example questions">
        {examples.map((q, i) => (
          <button key={q} type="button" aria-pressed={i === selected} onClick={() => setSelected(i)}>{q}</button>
        ))}
      </div>
      <div className="try-panel" aria-busy={!current}>
        {!current ? <div className="skeleton" /> : "failed" in current ? (
          <p className="small">The example search could not run. Nothing else is shown in its place.</p>
        ) : current.data.hits.length === 0 ? (
          <p className="small" data-testid="example-empty">No section in this snapshot matches “{query}”.</p>
        ) : (
          <>
            <ol className="mini-results">
              {current.data.hits.map((h) => (
                <li key={h.sid} data-testid="example-result" data-sid={h.sid}>
                  <p className="crumbs"><span>{repoLabel(h.repo)}</span><span aria-hidden="true">·</span><span>{h.area}</span></p>
                  <h3><Segments segs={h.title} /></h3>
                  <p className="mini-snippet">
                    {h.snippet.leading ? "… " : ""}<Segments segs={h.snippet.segments} />{h.snippet.trailing ? " …" : ""}
                  </p>
                  <SourceLink url={h.url} />
                </li>
              ))}
            </ol>
            <div className="try-foot">
              <button type="button" className="btn secondary" onClick={() => onOpen(query)}>
                See all {current.data.total.toLocaleString("en-US")} results <ArrowRightIcon />
              </button>
              <span className="small">Top 3 shown · ranked in {current.data.ms < 0.1 ? "under 0.1" : current.data.ms.toFixed(1)} ms</span>
            </div>
          </>
        )}
      </div>
    </section>
  );
}
