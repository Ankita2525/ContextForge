import { useEngine } from "../engine-context";
import { type Page, f2, f3, formatUtc, hashFor, kb, repoLabel } from "../lib";
import { Bars, EvidenceTabs, Fold, PageIntro } from "./EvidenceKit";

type View = "all" | "architecture" | "ranking" | "reliability" | "sources";
const pct = (n: number) => `${n.toFixed(1)}%`;
const signed = (n: number) => `${n >= 0 ? "+" : ""}${f3(n)}`;
const num = (n: number) => n.toLocaleString("en-US");

const TITLES: Record<View, [string, string]> = {
  all: ["Full evidence report", "Every measured number behind ContextForge, in one page, with what each can and cannot show."],
  architecture: ["Architecture", "How ContextForge finds relevant information and verifies its source."],
  ranking: ["Ranking quality", "How well keyword, semantic and hybrid ranking find the right documentation on a fixed test set, and how far those numbers can be trusted."],
  reliability: ["Reliability experiments", "What happened when the full local system was loaded, and when parts of it were switched off. Short trials on one machine, not an availability figure."],
  sources: ["Sources and provenance", "Exactly which documentation this demo searches, where it came from, and how it is licensed."],
};
const TAB_OF: Record<View, Page> = { all: "evidence", architecture: "architecture", ranking: "ranking", reliability: "reliability", sources: "sources" };

export function EvidencePage({ view = "all" }: { view?: View }) {
  const all = view === "all";
  const { info, engine } = useEngine();
  const m = info.manifest;
  const ev = info.evidence;
  const be = ev.browser_engine;
  const fe = ev.frozen_evaluation;
  const de = ev.distributed_experiments;
  const files = [m.files.docs, m.files.index, m.files.evidence, m.files.notices];
  const [title, lede] = TITLES[view];

  const heldArms = fe.heldout.arms;
  const heldValues = [heldArms.bm25["ndcg@10"], heldArms.vector["ndcg@10"], heldArms.hybrid["ndcg@10"]];
  const spread = Math.max(...heldValues) - Math.min(...heldValues);
  const refused = Object.values(de.load).flatMap((b) => Object.values(b.overload_c32_refused_pct));
  const kill = de.faults.primary_node_sigkill;
  const outage = de.faults.authority_outage_10s;
  const maxRps = Math.max(de.load.single_node.hybrid_c16.goodput_rps, de.load.three_node.hybrid_c16.goodput_rps);

  return (
    <>
      <PageIntro id="evidence-title" title={title}>{lede}</PageIntro>
      {view === "architecture" ? (
        <p className="intro-links"><a href={hashFor("search")}>Try the search</a><a href={hashFor("evidence")}>Full engineering evidence</a></p>
      ) : <EvidenceTabs current={TAB_OF[view]} />}

      {all ? (
        <section className="stat-row" aria-label="Experiment highlights">
          <div className="stat"><strong>{f3(be["ndcg@10"])}</strong><span>Public demo · nDCG@10 on {be.answerable_queries} development queries</span></div>
          <div className="stat"><strong>{num(kill.successes)}/{num(kill.requests)}</strong><span>Local three-node experiment · successful requests in one primary-node termination trial</span></div>
          <div className="stat"><strong>{outage.served_during_outage}</strong><span>Local authority outage · results served while PostgreSQL was offline for 10 seconds</span></div>
        </section>
      ) : null}

      {(all || view === "architecture") ? (
        <>
          <section className="block" aria-labelledby="arch-two">
            <h2 id="arch-two">Two ways to experience ContextForge</h2>
            <div className="arch-lanes">
              <article className="arch-lane arch-live">
                <h3>Public browser demo</h3><p>Available now, on this website.</p>
                <ol className="arch-list"><li><strong>Documentation snapshot</strong><span>Fixed, genuine source data</span></li><li><strong>Browser-based ranking</strong><span>BM25F keyword scoring</span></li><li><strong>Evidence and source</strong><span>Ranked excerpts you can inspect</span></li></ol>
              </article>
              <article className="arch-lane arch-local">
                <h3>Full system · tested locally</h3><p>Reproducible backend; not running in this public demo.</p>
                <ol className="arch-list"><li><strong>Connectors → PostgreSQL</strong><span>Versioned data and access rules</span></li><li><strong>Outbox worker → OpenSearch</strong><span>Keyword, vector and hybrid retrieval</span></li><li><strong>Authority verification</strong><span>Re-check version and permissions</span></li><li><strong>Search &amp; Context API</strong><span>Verified evidence for people and AI</span></li></ol>
              </article>
            </div>
          </section>
          <section className="block" aria-labelledby="ev-what">
            <h2 id="ev-what">What this static mode is</h2>
            <ul className="steps">
              <li><b>Real search, fixed data.</b> Each query is analysed and ranked (BM25F) in your browser over {num(m.counts.sections)} documentation sections. Nothing is canned and nothing you type leaves the page.</li>
              <li><b>A point-in-time snapshot,</b> not live upstream retrieval. It does not update, does not check permissions against a database, and says nothing about the health of any service.</li>
              <li><b>Keyword ranking only.</b> Semantic and hybrid ranking, the verified Context API and the synthetic access-control sandbox are part of the full local system and are not simulated here.</li>
            </ul>
          </section>
          <section className="block" aria-labelledby="ev-flow">
            <h2 id="ev-flow">How a query is answered</h2>
            <ol className="flow" aria-label="Pipeline">
              <li><span className="flow-title">Query</span><span>your text, never sent anywhere</span></li>
              <li><span className="flow-title">Analyse</span><span>tokens, identifier parts, stop words, Porter stems</span></li>
              <li><span className="flow-title">Rank</span><span>BM25F over the prebuilt postings: title weight {m.bm25.wTitle}, k1 {m.bm25.k1}, b {m.bm25.bBody}</span></li>
              <li><span className="flow-title">Explain</span><span>snippet, per-term score breakdown, pinned source link</span></li>
            </ol>
            <p className="small">The same analyser built the shipped index and analyses your query, so the two cannot drift. Parameters were fixed before any evaluation and not tuned. Behind this page, the full system is: documentation connector → PostgreSQL authority (versioned records, transactional outbox) → OpenSearch candidate index (BM25, vectors, hybrid RRF) → verified retrieval API (every result re-checked in one database snapshot) → Context API.</p>
          </section>
        </>
      ) : null}

      {(all || view === "ranking") ? (
        <>
          <section className="block" aria-labelledby="ev-browser">
            <h2 id="ev-browser">This demo’s engine versus OpenSearch keyword search</h2>
            <p>The public demo ranks with BM25F in your browser. On the {be.answerable_queries} development queries of the frozen evaluation (the one-shot held-out set was not used) it scores {f3(be["ndcg@10"])} nDCG@10, against {f3(be["opensearch_bm25_ndcg@10"])} for OpenSearch BM25 in the full local stack. Same queries and judgments for both.</p>
            <Bars idPrefix="browser" max={1} format={f3} rows={[
              { key: "page", label: "This demo", value: be["ndcg@10"] },
              { key: "os", label: "OpenSearch BM25", value: be["opensearch_bm25_ndcg@10"] },
            ]} />
            <p className="small">Paired difference in nDCG@10: {signed(be.delta_vs_opensearch_bm25)} (95% bootstrap interval {f3(be.ci95[0])} to {f3(be.ci95[1])}). The interval {be.ci_excludes_zero ? "excludes" : "includes"} zero, so {be.ci_excludes_zero ? "a difference is indicated" : "no difference between the two engines is established"}. Only {f3(be["judged@10"])} of this engine’s top-10 documents were judged (judgments were pooled from the OpenSearch arms and unjudged documents count as not relevant), so its figure is conservative; that does not make it better. {fe.dev.answerable_queries} queries and one AI annotator limit what any of these numbers can claim.</p>
            <Fold summary="Full numbers for this comparison" open={all}>
              <table className="arms" data-testid="browser-eval"><thead><tr><th scope="col">Engine</th><th className="num" scope="col">nDCG@10</th><th className="num" scope="col">Recall@10</th><th className="num" scope="col">MRR@10</th></tr></thead>
                <tbody>
                  <tr><td>This page (browser BM25F, {num(m.counts.sections)} sections)</td><td className="num">{f3(be["ndcg@10"])}</td><td className="num">{f3(be["recall@10"])}</td><td className="num">{f3(be["mrr@10"])}</td></tr>
                  <tr><td>OpenSearch BM25 (full local stack, recorded)</td><td className="num">{f3(be["opensearch_bm25_ndcg@10"])}</td><td className="num">{f3(fe.dev.arms.bm25["recall@10"])}</td><td className="num">{f3(fe.dev.arms.bm25["mrr@10"])}</td></tr>
                </tbody></table>
            </Fold>
          </section>

          <section className="block" aria-labelledby="ev-eval">
            <h2 id="ev-eval">Keyword, semantic and hybrid ranking (full local system only)</h2>
            <p>Frozen evaluation over the project’s documentation corpus: keyword (BM25), vector (bge-small embeddings) and hybrid (reciprocal-rank fusion) ranking. Only keyword ranking is available on this page.</p>
            <div className="chart" role="group" aria-label="Held-out relevance comparison">
              <h3>Held-out relevance · nDCG@10</h3>
              <p className="small">Scale 0–1 · {fe.heldout.answerable_queries} answerable queries · higher is better</p>
              <Bars idPrefix="heldout" format={f3} rows={[
                { key: "bm25", label: "Keyword", value: heldArms.bm25["ndcg@10"] },
                { key: "vector", label: "Semantic", value: heldArms.vector["ndcg@10"] },
                { key: "hybrid", label: "Hybrid", value: heldArms.hybrid["ndcg@10"] },
              ]} />
              <p className="small">Differences are not conclusive: the held-out confidence interval includes zero. AI-assisted single-annotator judgments.</p>
            </div>
            <p className="takeaway">The three methods land within {f3(spread)} nDCG@10 of one another on held-out queries. The hybrid-versus-keyword interval includes zero, so no method is claimed to be better.</p>
            <Fold summary="Full numbers by split" open={all}>
              <table className="arms" data-testid="frozen-eval"><thead><tr><th scope="col">Split</th><th scope="col">Arm</th><th className="num" scope="col">nDCG@10</th><th className="num" scope="col">Recall@10</th><th className="num" scope="col">MRR@10</th></tr></thead>
                <tbody>
                  {(["dev", "heldout"] as const).flatMap((split) =>
                    (["bm25", "vector", "hybrid"] as const).map((arm) => (
                      <tr key={`${split}-${arm}`}><td>{split === "dev" ? `dev (${fe.dev.answerable_queries} queries)` : `held-out (${fe.heldout.answerable_queries} queries)`}</td><td>{arm}</td>
                        <td className="num">{f3(fe[split].arms[arm]["ndcg@10"])}</td><td className="num">{f3(fe[split].arms[arm]["recall@10"])}</td><td className="num">{f3(fe[split].arms[arm]["mrr@10"])}</td></tr>
                    )))}
                </tbody></table>
              <p className="small">Hybrid minus BM25 in nDCG@10: dev {signed(fe.dev["hybrid_vs_bm25_ndcg@10"].delta)} (interval {f3(fe.dev["hybrid_vs_bm25_ndcg@10"].ci95[0])} to {f3(fe.dev["hybrid_vs_bm25_ndcg@10"].ci95[1])}); held-out {signed(fe.heldout["hybrid_vs_bm25_ndcg@10"].delta)} (interval {f3(fe.heldout["hybrid_vs_bm25_ndcg@10"].ci95[0])} to {f3(fe.heldout["hybrid_vs_bm25_ndcg@10"].ci95[1])}). On the held-out split the interval includes zero, so <b>hybrid superiority is not established</b>; the dev split was also used for sensitivity checks. Judgments are AI-assisted by a single annotator and not independently human-verified.</p>
            </Fold>
          </section>
        </>
      ) : null}

      {(all || view === "reliability") ? (
        <section className="block" aria-labelledby="ev-dist">
          <h2 id="ev-dist">Load and failure experiments on the full local system</h2>
          <p>{de.environment}. Closed-loop load against the verified HTTP API (one API process, one PostgreSQL authority), documentation-only public profile. These are same-machine containers, short trials and single runs, not independent hardware.</p>
          <section className="stat-row" aria-label="Key outcomes">
            <div className="stat"><strong>{outage.served_during_outage}</strong><span>results served during a 10-second authority outage. {num(outage.failed)} requests failed closed (HTTP 503) instead of returning unverified data.</span></div>
            <div className="stat"><strong>{num(kill.successes)} / {num(kill.requests)}</strong><span>requests succeeded while the node holding the primary shard was killed (longest gap between successes {f2(kill.longest_success_gap_s)} s).</span></div>
            <div className="stat"><strong>{pct(Math.min(...refused))} – {pct(Math.max(...refused))}</strong><span>of requests were refused with HTTP 429 at 32 concurrent clients: deliberate load shedding, not errors.</span></div>
          </section>
          <div className="chart" role="group" aria-label="Hybrid throughput comparison">
            <h3>Hybrid throughput · 16 concurrent clients</h3>
            <p className="small">Successful requests per second · bars share a zero baseline</p>
            <Bars idPrefix="throughput" max={maxRps} format={(n) => `${f2(n)} req/s`} rows={[
              { key: "single_node", label: "1 node", value: de.load.single_node.hybrid_c16.goodput_rps },
              { key: "three_node", label: "3 nodes", value: de.load.three_node.hybrid_c16.goodput_rps },
            ]} />
            <p className="small">In these local trials, adding replicas did not increase throughput. The experiment tested resilience, not production scale.</p>
          </div>
          <p className="small">The three-node cluster was <b>not</b> faster than one node. Failures during overload were deliberate load shedding (HTTP 429), not errors.</p>
          <p className="small">This is not a high-availability claim: the API and the database are single instances, and short single-machine trials cannot establish an availability figure.</p>
          <Fold summary="Full load and fault tables" open={all}>
            <table className="arms" data-testid="dist-load"><thead><tr><th scope="col">Topology</th><th className="num" scope="col">Hybrid goodput @16 clients</th><th className="num" scope="col">Hybrid p95 @16</th><th className="num" scope="col">Overload refusals @32 (HTTP 429)</th><th scope="col">Predeclared targets</th></tr></thead>
              <tbody>
                {([["Single OpenSearch node", de.load.single_node], ["Three OpenSearch nodes", de.load.three_node]] as const).map(([label, b]) => {
                  const r = Object.values(b.overload_c32_refused_pct);
                  return <tr key={label}><td>{label}</td><td className="num">{f2(b.hybrid_c16.goodput_rps)} req/s</td><td className="num">{f2(b.hybrid_c16.p95_ms)} ms</td><td className="num">{pct(Math.min(...r))} to {pct(Math.max(...r))}</td><td>{b.slo_passed} met</td></tr>;
                })}
              </tbody></table>
            <table className="arms" data-testid="dist-faults"><thead><tr><th scope="col">Fault (one trial each)</th><th scope="col">Result</th></tr></thead>
              <tbody>
                <tr><td>Kill the node holding the primary shard (SIGKILL)</td><td>{num(kill.successes)} of {num(kill.requests)} requests succeeded; longest gap between successes {f2(kill.longest_success_gap_s)} s; cluster green {f2(kill.green_after_restart_s)} s after restart</td></tr>
                <tr><td>Gracefully stop a node</td><td>{num(de.faults.primary_node_graceful_stop.successes)} of {num(de.faults.primary_node_graceful_stop.requests)} requests succeeded; longest gap {f2(de.faults.primary_node_graceful_stop.longest_success_gap_s)} s; green {f2(de.faults.primary_node_graceful_stop.green_after_restart_s)} s after restart</td></tr>
                <tr><td>Stop the PostgreSQL authority for 10 s</td><td>{num(outage.failed)} of {num(outage.requests)} requests failed, all HTTP 503; {outage.served_during_outage} results were served during the outage (the system fails closed instead of serving unverified results)</td></tr>
              </tbody></table>
          </Fold>
        </section>
      ) : null}

      {(all || view === "sources") ? (
        <>
          <section className="block" aria-labelledby="ev-snap">
            <h2 id="ev-snap">This snapshot</h2>
            <table className="kv" data-testid="snapshot-table"><tbody>
              <tr><th scope="row">Version</th><td className="numeric">{m.version}</td></tr>
              <tr><th scope="row">Content fingerprint (SHA-256)</th><td className="numeric">{m.fingerprint_sha256}</td></tr>
              <tr><th scope="row">Index built</th><td>{formatUtc(m.built_at)}</td></tr>
              <tr><th scope="row">Corpus</th><td>{num(m.counts.sections)} sections · {m.counts.documents} pages · {num(m.counts.terms)} index terms · {num(m.counts.postings)} postings</td></tr>
              {m.sources.map((s) => (
                <tr key={s.repo}><th scope="row">{repoLabel(s.repo)}</th><td>commit <code>{s.commit.slice(0, 12)}</code> from {formatUtc(s.commit_time)}; fetched {formatUtc(s.fetched_at)}; {s.license_spdx}</td></tr>
              ))}
              <tr><th scope="row">Loaded in this session</th><td>{info.loadMs.toFixed(0)} ms (download, integrity check, validation and index build; {engine.mode === "worker" ? "in a Web Worker" : "on the main thread"})</td></tr>
            </tbody></table>
            <Fold summary="Files downloaded by this page" open={all}>
              <p className="small">Sizes are uncompressed; your server may compress them. Each file’s SHA-256 is verified before it is used.</p>
              <table className="arms"><thead><tr><th scope="col">File</th><th className="num" scope="col">Size</th><th scope="col">SHA-256 (verified before use)</th></tr></thead>
                <tbody>{files.map((f) => <tr key={f.name}><td><code>{f.name}</code></td><td className="num">{kb(f.bytes)}</td><td><code>{f.sha256.slice(0, 16)}…</code></td></tr>)}</tbody></table>
            </Fold>
          </section>
          <section className="block" aria-labelledby="ev-cover">
            <h2 id="ev-cover">What is covered</h2>
            <p>{m.areas.length} areas of documentation across {m.sources.length} sources. Use the “Section of the docs” filter on the search page to search within one of them.</p>
            <Fold summary={`Browse the ${m.areas.length} documentation areas`} open={all}>
              <ul className="coverage">
                {m.areas.map((a) => <li key={`${a.repo}/${a.area}`}><b>{repoLabel(a.repo)}</b> · {a.area} <span className="small">({a.sections} sections)</span></li>)}
              </ul>
            </Fold>
          </section>
          <section className="block" aria-labelledby="ev-limits">
            <h2 id="ev-limits">Limits</h2>
            <ul className="steps">
              <li>Coverage: two documentation sets, not the web. Absence of a result means absence from this snapshot only.</li>
              <li>Freshness: as of the commits and times above. Upstream changes after that are not reflected.</li>
              <li>Rights: excerpts are modified, attributed copies under the MIT and Apache-2.0 licences; see <a href={hashFor("notices")}>Notices</a>. Held-back material is listed in the publication inventory.</li>
              <li>No uptime, scale or production-readiness claim is made. The numbers on the evidence pages describe local experiments on one machine.</li>
            </ul>
            <Fold summary="Recorded files the evidence numbers come from" open={all}>
              <ul className="small steps">{Object.entries(ev.sources).map(([path, h]) => <li key={path}><code>{path}</code> · sha256 <code>{h.slice(0, 12)}…</code></li>)}</ul>
            </Fold>
          </section>
        </>
      ) : null}
    </>
  );
}
