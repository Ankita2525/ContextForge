import { useEngine } from "../engine-context";
import { f2, f3, formatUtc, kb, repoLabel } from "../lib";

const pct = (n: number) => `${n.toFixed(1)}%`;

export function EvidencePage() {
  const { info, engine } = useEngine();
  const m = info.manifest;
  const ev = info.evidence;
  const be = ev.browser_engine;
  const fe = ev.frozen_evaluation;
  const de = ev.distributed_experiments;
  const files = [m.files.docs, m.files.index, m.files.evidence, m.files.notices];
  return (
    <>
      <section className="hero page-intro"><h1>Evidence and architecture</h1>
        <p className="lede">What this page can and cannot show, how a query is answered, and the measured results behind the project, with their limits stated next to the numbers.</p></section>

      <section className="panel" aria-labelledby="ev-what">
        <h2 id="ev-what">What this static mode is</h2>
        <ul className="steps">
          <li><b>Real search, fixed data.</b> Each query is analysed and ranked (BM25F) in your browser over {m.counts.sections.toLocaleString("en-US")} documentation sections. Nothing is canned and nothing you type leaves the page.</li>
          <li><b>A point-in-time snapshot,</b> not live upstream retrieval. It does not update, does not check permissions against a database, and says nothing about the health of any service.</li>
          <li><b>Keyword ranking only.</b> Semantic and hybrid ranking, the verified Context API and the synthetic access-control sandbox are part of the full local system and are not simulated here.</li>
        </ul>
      </section>

      <section className="panel" aria-labelledby="ev-snap">
        <h2 id="ev-snap">This snapshot</h2>
        <table className="kv" data-testid="snapshot-table"><tbody>
          <tr><th scope="row">Version</th><td className="numeric">{m.version}</td></tr>
          <tr><th scope="row">Content fingerprint (SHA-256)</th><td className="numeric">{m.fingerprint_sha256}</td></tr>
          <tr><th scope="row">Index built</th><td>{formatUtc(m.built_at)}</td></tr>
          <tr><th scope="row">Corpus</th><td>{m.counts.sections.toLocaleString("en-US")} sections · {m.counts.documents} pages · {m.counts.terms.toLocaleString("en-US")} index terms · {m.counts.postings.toLocaleString("en-US")} postings</td></tr>
          {m.sources.map((s) => (
            <tr key={s.repo}><th scope="row">{repoLabel(s.repo)}</th><td>commit <code>{s.commit.slice(0, 12)}</code> from {formatUtc(s.commit_time)}; fetched {formatUtc(s.fetched_at)}; {s.license_spdx}</td></tr>
          ))}
          <tr><th scope="row">Loaded in this session</th><td>{info.loadMs.toFixed(0)} ms (download, integrity check, validation and index build; {engine.mode === "worker" ? "in a Web Worker" : "on the main thread"})</td></tr>
        </tbody></table>
        <h3>Files downloaded (uncompressed; your server may compress them)</h3>
        <table className="arms"><thead><tr><th scope="col">File</th><th className="num" scope="col">Size</th><th scope="col">SHA-256 (verified before use)</th></tr></thead>
          <tbody>{files.map((f) => <tr key={f.name}><td><code>{f.name}</code></td><td className="num">{kb(f.bytes)}</td><td><code>{f.sha256.slice(0, 16)}…</code></td></tr>)}</tbody></table>
      </section>

      <section className="panel" aria-labelledby="ev-flow">
        <h2 id="ev-flow">How a query is answered</h2>
        <ol className="flow" aria-label="Pipeline">
          <li><span className="flow-title">Query</span><span>your text, never sent anywhere</span></li>
          <li><span className="flow-title">Analyse</span><span>tokens, identifier parts, stop words, Porter stems</span></li>
          <li><span className="flow-title">Rank</span><span>BM25F over the prebuilt postings: title weight {m.bm25.wTitle}, k1 {m.bm25.k1}, b {m.bm25.bBody}</span></li>
          <li><span className="flow-title">Explain</span><span>snippet, per-term score breakdown, pinned source link</span></li>
        </ol>
        <p className="small">The same analyser built the shipped index and analyses your query, so the two cannot drift. Parameters were fixed before any evaluation and not tuned. Behind this page, the full system is: documentation connector → PostgreSQL authority (versioned records, transactional outbox) → OpenSearch candidate index (BM25, vectors, hybrid RRF) → verified retrieval API (every result re-checked in one database snapshot) → Context API.</p>
      </section>

      <section className="panel" aria-labelledby="ev-browser">
        <h2 id="ev-browser">Measured: this browser engine</h2>
        <p>Dev split of the frozen evaluation ({be.answerable_queries} answerable queries; the one-shot held-out split was not used). Same queries and judgments as the OpenSearch BM25 arm of the full local stack.</p>
        <table className="arms" data-testid="browser-eval"><thead><tr><th scope="col">Engine</th><th className="num" scope="col">nDCG@10</th><th className="num" scope="col">Recall@10</th><th className="num" scope="col">MRR@10</th></tr></thead>
          <tbody>
            <tr><td>This page (browser BM25F, {m.counts.sections.toLocaleString("en-US")} sections)</td><td className="num">{f3(be["ndcg@10"])}</td><td className="num">{f3(be["recall@10"])}</td><td className="num">{f3(be["mrr@10"])}</td></tr>
            <tr><td>OpenSearch BM25 (full local stack, recorded)</td><td className="num">{f3(be["opensearch_bm25_ndcg@10"])}</td><td className="num">{f3(fe.dev.arms.bm25["recall@10"])}</td><td className="num">{f3(fe.dev.arms.bm25["mrr@10"])}</td></tr>
          </tbody></table>
        <p className="small">Paired difference in nDCG@10: {be.delta_vs_opensearch_bm25 >= 0 ? "+" : ""}{f3(be.delta_vs_opensearch_bm25)} (95% bootstrap interval {f3(be.ci95[0])} to {f3(be.ci95[1])}). The interval {be.ci_excludes_zero ? "excludes" : "includes"} zero, so {be.ci_excludes_zero ? "a difference is indicated" : "no difference between the two engines is established"}. Only {f3(be["judged@10"])} of this engine’s top-10 documents were judged (judgments were pooled from the OpenSearch arms and unjudged documents count as not relevant), so its figure is conservative; that does not make it better. {fe.dev.answerable_queries} queries and one AI annotator limit what any of these numbers can claim.</p>
      </section>

      <section className="panel" aria-labelledby="ev-eval">
        <h2 id="ev-eval">Measured: the full local stack (not available on this page)</h2>
        <p>Frozen evaluation over the project’s documentation corpus: keyword (BM25), vector (bge-small embeddings) and hybrid (reciprocal-rank fusion) ranking.</p>
        <table className="arms" data-testid="frozen-eval"><thead><tr><th scope="col">Split</th><th scope="col">Arm</th><th className="num" scope="col">nDCG@10</th><th className="num" scope="col">Recall@10</th><th className="num" scope="col">MRR@10</th></tr></thead>
          <tbody>
            {(["dev", "heldout"] as const).flatMap((split) =>
              (["bm25", "vector", "hybrid"] as const).map((arm) => (
                <tr key={`${split}-${arm}`}><td>{split === "dev" ? `dev (${fe.dev.answerable_queries} queries)` : `held-out (${fe.heldout.answerable_queries} queries)`}</td><td>{arm}</td>
                  <td className="num">{f3(fe[split].arms[arm]["ndcg@10"])}</td><td className="num">{f3(fe[split].arms[arm]["recall@10"])}</td><td className="num">{f3(fe[split].arms[arm]["mrr@10"])}</td></tr>
              )))}
          </tbody></table>
        <p className="small">Hybrid minus BM25 in nDCG@10: dev {fe.dev["hybrid_vs_bm25_ndcg@10"].delta >= 0 ? "+" : ""}{f3(fe.dev["hybrid_vs_bm25_ndcg@10"].delta)} (interval {f3(fe.dev["hybrid_vs_bm25_ndcg@10"].ci95[0])} to {f3(fe.dev["hybrid_vs_bm25_ndcg@10"].ci95[1])}); held-out {fe.heldout["hybrid_vs_bm25_ndcg@10"].delta >= 0 ? "+" : ""}{f3(fe.heldout["hybrid_vs_bm25_ndcg@10"].delta)} (interval {f3(fe.heldout["hybrid_vs_bm25_ndcg@10"].ci95[0])} to {f3(fe.heldout["hybrid_vs_bm25_ndcg@10"].ci95[1])}). On the held-out split the interval includes zero, so <b>hybrid superiority is not established</b>; the dev split was also used for sensitivity checks. Judgments are AI-assisted by a single annotator and not independently human-verified.</p>
      </section>

      <section className="panel" aria-labelledby="ev-dist">
        <h2 id="ev-dist">Measured: local distributed experiments</h2>
        <p>{de.environment}. Closed-loop load against the verified HTTP API (one API process, one PostgreSQL authority), documentation-only public profile. These are same-machine containers, short trials and single runs, not independent hardware.</p>
        <table className="arms" data-testid="dist-load"><thead><tr><th scope="col">Topology</th><th className="num" scope="col">Hybrid goodput @16 clients</th><th className="num" scope="col">Hybrid p95 @16</th><th className="num" scope="col">Overload refusals @32 (HTTP 429)</th><th scope="col">Predeclared targets</th></tr></thead>
          <tbody>
            {([["Single OpenSearch node", de.load.single_node], ["Three OpenSearch nodes", de.load.three_node]] as const).map(([label, b]) => {
              const r = Object.values(b.overload_c32_refused_pct);
              return <tr key={label}><td>{label}</td><td className="num">{f2(b.hybrid_c16.goodput_rps)} req/s</td><td className="num">{f2(b.hybrid_c16.p95_ms)} ms</td><td className="num">{pct(Math.min(...r))} to {pct(Math.max(...r))}</td><td>{b.slo_passed} met</td></tr>;
            })}
          </tbody></table>
        <p className="small">The three-node cluster was <b>not</b> faster than one node. Failures during overload were deliberate load shedding (HTTP 429), not errors.</p>
        <table className="arms" data-testid="dist-faults"><thead><tr><th scope="col">Fault (one trial each)</th><th scope="col">Result</th></tr></thead>
          <tbody>
            <tr><td>Kill the node holding the primary shard (SIGKILL)</td><td>{de.faults.primary_node_sigkill.successes.toLocaleString("en-US")} of {de.faults.primary_node_sigkill.requests.toLocaleString("en-US")} requests succeeded; longest gap between successes {f2(de.faults.primary_node_sigkill.longest_success_gap_s)} s; cluster green {f2(de.faults.primary_node_sigkill.green_after_restart_s)} s after restart</td></tr>
            <tr><td>Gracefully stop a node</td><td>{de.faults.primary_node_graceful_stop.successes.toLocaleString("en-US")} of {de.faults.primary_node_graceful_stop.requests.toLocaleString("en-US")} requests succeeded; longest gap {f2(de.faults.primary_node_graceful_stop.longest_success_gap_s)} s; green {f2(de.faults.primary_node_graceful_stop.green_after_restart_s)} s after restart</td></tr>
            <tr><td>Stop the PostgreSQL authority for 10 s</td><td>{de.faults.authority_outage_10s.failed.toLocaleString("en-US")} of {de.faults.authority_outage_10s.requests.toLocaleString("en-US")} requests failed, all HTTP 503; {de.faults.authority_outage_10s.served_during_outage} results were served during the outage (the system fails closed instead of serving unverified results)</td></tr>
          </tbody></table>
        <p className="small">This is not a high-availability claim: the API and the database are single instances, and short single-machine trials cannot establish an availability figure.</p>
      </section>

      <section className="panel" aria-labelledby="ev-limits">
        <h2 id="ev-limits">Limits</h2>
        <ul className="steps">
          <li>Coverage: two documentation sets, not the web. Absence of a result means absence from this snapshot only.</li>
          <li>Freshness: as of the commits and times above. Upstream changes after that are not reflected.</li>
          <li>Rights: excerpts are modified, attributed copies under the MIT and Apache-2.0 licences; see Notices. Held-back material is listed in the publication inventory.</li>
          <li>No uptime, scale or production-readiness claim is made. The numbers above describe local experiments on one machine.</li>
        </ul>
        <h3>Sources of the numbers above</h3>
        <ul className="small steps">{Object.entries(ev.sources).map(([path, h]) => <li key={path}><code>{path}</code> · sha256 <code>{h.slice(0, 12)}…</code></li>)}</ul>
      </section>
    </>
  );
}
