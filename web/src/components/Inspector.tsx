import { useEffect, useRef } from "react";
import { formatUtc } from "@/lib/format";
import { rrfBreakdown } from "@/lib/rrf";
import type { SearchResponse, SearchResult } from "@/lib/schemas";
import { CloseIcon } from "./Icons";
import { SourceLink } from "./SourceLink";

const f = (n: number | null, d = 4) => (n === null ? "—" : n.toFixed(d));

export function Inspector({ result, response, onClose }: { result: SearchResult; response: SearchResponse; onClose: () => void }) {
  const r = result.ranking;
  const served = response.retrieval;
  const rrf = served === "hybrid_rrf" ? rrfBreakdown(r, response.rrf_k) : null;
  const total = rrf?.sum ?? 0;
  const root = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const resultId = result.record_id;
  useEffect(() => {
    // The panel sits after the whole result list in reading/tab order, so on EVERY screen size
    // focus moves to it when it opens (Close returns focus to the result's Inspect button). On
    // narrow screens it also renders below the results, so scroll it into view.
    if (typeof window !== "undefined" && window.matchMedia?.("(max-width: 999px)").matches) {
      root.current?.scrollIntoView?.({ block: "start" });
    }
    heading.current?.focus({ preventScroll: true });
  }, [resultId]);
  return (
    <aside className="aside" aria-label="Ranking inspector" ref={root}>
      <div className="panel inspector-panel">
        <button className="btn sm ghost close" type="button" onClick={onClose} aria-label="Close inspector">
          <CloseIcon /> Close
        </button>
        <h2 ref={heading} tabIndex={-1}>Ranking inspector</h2>
        <p className="small">Result #{result.rank} · {response.retrieval.replace("_", " ")} · verified data only</p>

        <p className="inspected-title">{result.title}</p>
        <h3>Why it ranks here</h3>
        <table className="arms">
          <thead>
            <tr><th>Arm</th><th className="num">Rank</th><th className="num">Raw score</th>{rrf ? <th className="num">RRF term</th> : null}</tr>
          </thead>
          <tbody>
            {served !== "vector_knn" ? (
              <tr><td>Keyword (BM25)</td><td className="num">{r.lexical_rank ?? "—"}</td><td className="num">{f(r.lexical_score, 2)}</td>{rrf ? <td className="num">{r.lexical_rank !== null && rrf.k ? (1 / (rrf.k + r.lexical_rank)).toFixed(5) : "—"}</td> : null}</tr>
            ) : null}
            {served !== "bm25_lexical" ? (
              <tr><td>Semantic (vector)</td><td className="num">{r.vector_rank ?? "—"}</td><td className="num">{f(r.vector_score, 4)}</td>{rrf ? <td className="num">{r.vector_rank !== null && rrf.k ? (1 / (rrf.k + r.vector_rank)).toFixed(5) : "—"}</td> : null}</tr>
            ) : null}
          </tbody>
        </table>
        {rrf ? (
          <>
            <p className="small">
              Reciprocal rank fusion with k = {rrf.k}: each arm contributes 1 / (k + rank), and the contributions add up to the fused score{" "}
              <b className="numeric">{rrf.fused.toFixed(5)}</b>
              {rrf.delta < 1e-9 ? " (matches the sum exactly)." : ` (differs from the recomputed sum by ${rrf.delta.toExponential(1)}).`}
            </p>
            {rrf.terms.map((t) => (
              <div key={t.arm}>
                <span className="small">{t.arm === "lexical" ? "Keyword" : "Semantic"} share of the fused score</span>
                <div className="bar" role="img" aria-label={`${t.arm} contributes ${(100 * t.term / total).toFixed(0)} percent of the fused score`}>
                  <i style={{ width: `${(100 * t.term) / total}%` }} />
                </div>
              </div>
            ))}
            {rrf.terms.length < 2 ? <p className="small">The other arm did not return this result among its verified candidates, so it contributes nothing.</p> : null}
          </>
        ) : null}
        <p className="small">
          BM25 and cosine scores use different scales and are shown only as raw values: they cannot be compared or turned into a percentage. Ranks are positions among <i>verified</i> candidates, so they have no gaps.
        </p>

        <h3>Identity</h3>
        <table className="kv"><tbody>
          <tr><th>Source ID</th><td><code>{result.source_id}</code></td></tr>
          {result.parent_id ? <tr><th>Parent document</th><td><code>{result.parent_id}</code></td></tr> : null}
          {result.path ? <tr><th>Path / anchor</th><td><code>{result.path}{result.anchor ? `#${result.anchor}` : ""}</code></td></tr> : null}
          <tr><th>Record ID</th><td><code>{result.record_id}</code></td></tr>
          <tr><th>Version</th><td>{result.version_seq} · <code>{result.source_version}</code></td></tr>
          {response.unit === "document" ? <tr><th>Sections in window</th><td>{result.sections_in_candidates}</td></tr> : null}
        </tbody></table>

        <h3>Freshness and verification</h3>
        <table className="kv"><tbody>
          <tr><th>Source updated</th><td>{formatUtc(result.source_updated_at, true)}</td></tr>
          <tr><th>Indexed</th><td>{formatUtc(result.indexed_at, true)}</td></tr>
          <tr><th>Verified</th><td>{formatUtc(response.verification.verified_at, true)}</td></tr>
        </tbody></table>
        <p className="small">{response.verification.semantics}</p>
        <p className="small">A pinned documentation snapshot is not a live view of the upstream project: “source updated” is the pinned commit’s time.</p>

        <h3>Source and rights</h3>
        <table className="kv"><tbody>
          <tr><th>Rights status</th><td>{result.rights_status ?? "unknown"}</td></tr>
          <tr><th>Repository licence</th><td>{result.repository_license_spdx}</td></tr>
        </tbody></table>
        <p className="small">{result.attribution}</p>
        <p><SourceLink url={result.source_url} /></p>
        <p className="small">Source text is untrusted data and is displayed as plain text only.</p>
      </div>
    </aside>
  );
}
