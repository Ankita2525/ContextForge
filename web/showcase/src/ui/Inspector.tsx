import { useEffect, useState } from "react";
import type { ExplainResponse, HitView } from "../engine/core.ts";
import { f2, f3, repoLabel } from "../lib";
import { useEngine } from "../engine-context";
import { CloseIcon } from "../../../src/components/Icons";

/** Mounted with a `key` per (section, query), so its state resets by remounting, not by effects. */
export function Inspector({ hit, query, unknown, onClose }: { hit: HitView; query: string; unknown: string[]; onClose: () => void }) {
  const { engine, info } = useEngine();
  const [ex, setEx] = useState<ExplainResponse | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    engine.explain(hit.sid, query).then((r) => live && setEx(r)).catch(() => live && setFailed(true));
    return () => { live = false; };
  }, [engine, hit.sid, query]);
  const p = info.manifest.bm25;
  const src = info.manifest.sources.find((s) => s.repo === hit.repo);
  const max = ex ? Math.max(...ex.rows.map((r) => r.contribution), 1e-9) : 1;
  return (
    <aside className="aside" aria-label="Ranking inspector">
      <section className="panel inspector-panel" data-testid="inspector">
        <button type="button" className="btn sm ghost close" onClick={onClose} aria-label="Close inspector"><CloseIcon /></button>
        <h2>Ranking inspector</h2>
        <p className="inspected-title">{hit.title.map((s) => s.text).join("")}</p>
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
            <p className="small">score = Σ idf(t) · tf′ / (k1 + tf′), with tf′ combining the length-normalised title and body counts. k1 = {p.k1}, b = {p.bBody}, title weight {p.wTitle}, body weight {p.wBody}. These were set before any evaluation and not tuned. idf = ln(1 + (N − df + 0.5) / (df + 0.5)).</p>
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
}
