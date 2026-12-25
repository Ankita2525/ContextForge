import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import type { ExplainResponse, HitView } from "../engine/core.ts";
import { f2, f3, repoLabel } from "../lib";
import { useEngine } from "../engine-context";
import { CloseIcon } from "../../../src/components/Icons";

const FOCUSABLE = 'button, a[href], summary, input, select, textarea, [tabindex]:not([tabindex="-1"])';

/** Mounted with a `key` per (section, query), so its state resets by remounting, not by effects.
 * Wide screens: a side panel next to the results. Narrow screens (`sheet`): a modal bottom sheet, because a
 * panel rendered after ten result cards would open far off-screen. Focus moves in on open; the parent
 * returns it to the result's button on close. */
export function Inspector({ hit, query, unknown, sheet, onClose }: { hit: HitView; query: string; unknown: string[]; sheet: boolean; onClose: () => void }) {
  const { engine, info } = useEngine();
  const [ex, setEx] = useState<ExplainResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const root = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    let live = true;
    engine.explain(hit.sid, query).then((r) => live && setEx(r)).catch(() => live && setFailed(true));
    return () => { live = false; };
  }, [engine, hit.sid, query]);

  useEffect(() => { heading.current?.focus(); }, []);
  useEffect(() => {
    if (!sheet) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden"; // the page behind a modal sheet must not scroll
    return () => { document.body.style.overflow = previous; };
  }, [sheet]);

  const onKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    if (e.key === "Escape") { e.stopPropagation(); onClose(); return; }
    if (!sheet || e.key !== "Tab" || !root.current) return;
    const items = [...root.current.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => el.offsetParent !== null || el === document.activeElement);
    const first = items[0];
    const last = items[items.length - 1];
    if (!first || !last) return;
    const active = document.activeElement;
    if (e.shiftKey && (active === first || active === heading.current)) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && active === last) { e.preventDefault(); first.focus(); }
  };

  const p = info.manifest.bm25;
  const src = info.manifest.sources.find((s) => s.repo === hit.repo);
  const max = ex ? Math.max(...ex.rows.map((r) => r.contribution), 1e-9) : 1;
  const panel = (
    <aside
      ref={root} className={`inspector${sheet ? " inspector-sheet" : ""}`} aria-label="Ranking inspector"
      role={sheet ? "dialog" : "complementary"} aria-modal={sheet ? true : undefined} onKeyDown={onKeyDown}
    >
      <section className="panel inspector-panel" data-testid="inspector">
        <button type="button" className="btn sm ghost close" onClick={onClose} aria-label="Close inspector"><CloseIcon /></button>
        <h2 ref={heading} tabIndex={-1}>Ranking inspector</h2>
        <p className="inspected-title">{hit.title.map((s) => s.text).join("")}</p>
        <p className="small">Every query word found in this section adds to its score. Rarer words, and words in the title, add more.</p>
        {failed ? <p className="small" role="alert">The score breakdown could not be computed.</p> : null}
        {ex ? (
          <>
            <table className="kv"><tbody>
              <tr><th scope="row">Rank</th><td>#{hit.rank}</td></tr>
              <tr><th scope="row">BM25F score</th><td className="numeric" data-testid="inspector-score">{f3(ex.score)}</td></tr>
              <tr><th scope="row">Section length</th><td className="numeric">{ex.lenBody} body terms (average {f2(ex.avgBody)}), {ex.lenTitle} title terms (average {f2(ex.avgTitle)})</td></tr>
              <tr><th scope="row">Collection</th><td className="numeric">{ex.n.toLocaleString("en-US")} sections</td></tr>
            </tbody></table>
            <h3>Query analysis</h3>
            <p className="small">Stop words are dropped and words are stemmed, exactly as when the index was built.</p>
            <p>{ex.rows.map((r) => <code key={r.term} className="term">{r.term}</code>)}{unknown.map((t) => <code key={t} className="term absent" title="not in any section">{t}</code>)}</p>
            <h3>Score breakdown</h3>
            <table className="arms" data-testid="breakdown">
              <thead><tr><th scope="col">Term</th><th className="num" scope="col">Sections</th><th className="num" scope="col">IDF</th><th className="num" scope="col">tf title/body</th><th className="num" scope="col">Adds</th></tr></thead>
              <tbody>
                {ex.rows.map((r) => (
                  <tr key={r.term}>
                    <td><code>{r.term}</code><svg className="contrib" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true" focusable="false"><rect width="100" height="6" className="contrib-bg" /><rect width={Math.max(2, (100 * r.contribution) / max)} height="6" className="contrib-fg" /></svg></td>
                    <td className="num">{r.df}</td><td className="num">{f2(r.idf)}</td><td className="num">{r.tfTitle}/{r.tfBody}</td><td className="num">{f3(r.contribution)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <details className="formula">
              <summary>How the score is computed</summary>
              <p className="small">score = Σ idf(t) · tf′ / (k1 + tf′), with tf′ combining the length-normalised title and body counts. k1 = {p.k1}, b = {p.bBody}, title weight {p.wTitle}, body weight {p.wBody}. These were set before any evaluation and not tuned. idf = ln(1 + (N − df + 0.5) / (df + 0.5)).</p>
            </details>
          </>
        ) : failed ? null : <div className="skeleton" />}
        <h3>Provenance</h3>
        <table className="kv"><tbody>
          <tr><th scope="row">Source</th><td>{repoLabel(hit.repo)}</td></tr>
          <tr><th scope="row">File</th><td>{hit.path}</td></tr>
          <tr><th scope="row">Section</th><td>{hit.anchor}</td></tr>
          <tr><th scope="row">File blob</th><td className="numeric">{hit.blob}</td></tr>
          <tr><th scope="row">Pinned commit</th><td className="numeric">{src?.commit}</td></tr>
          <tr><th scope="row">Licence</th><td>{src?.license_spdx}</td></tr>
        </tbody></table>
      </section>
    </aside>
  );
  return sheet ? <div className="sheet-backdrop" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>{panel}</div> : panel;
}
