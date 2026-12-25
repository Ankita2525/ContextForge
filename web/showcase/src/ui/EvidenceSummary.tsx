import { useEngine } from "../engine-context";
import { f2, f3, hashFor, repoLabel } from "../lib";
import { ArrowRightIcon } from "./icons";
import { EvidenceTabs, PageIntro } from "./EvidenceKit";

const num = (n: number) => n.toLocaleString("en-US");

/** The evidence in four plain statements. Every figure is read from the recorded evidence or the manifest. */
export function EvidenceSummary() {
  const { info } = useEngine();
  const { manifest: m, evidence: e } = info;
  const be = e.browser_engine;
  const held = e.frozen_evaluation.heldout;
  const heldDelta = held["hybrid_vs_bm25_ndcg@10"];
  const values = [held.arms.bm25["ndcg@10"], held.arms.vector["ndcg@10"], held.arms.hybrid["ndcg@10"]];
  const spread = Math.max(...values) - Math.min(...values);
  const kill = e.distributed_experiments.faults.primary_node_sigkill;
  const outage = e.distributed_experiments.faults.authority_outage_10s;
  const commits = m.sources.map((s) => `${repoLabel(s.repo)} at ${s.commit.slice(0, 7)}`).join(" and ");

  return (
    <>
      <PageIntro id="evidence-title" title="Evidence">
        What was measured, and what each result can and cannot show. Only keyword search runs in this public demo; numbers from the full system are labelled as recorded on the local setup.
      </PageIntro>
      <EvidenceTabs current="workspace" />
      <ol className="findings" aria-label="Key findings">
        <li>
          <div className="finding-fig"><strong>{f3(be["ndcg@10"])}</strong><span>nDCG@10, this demo</span></div>
          <div className="finding-body">
            <h2>{be.ci_excludes_zero ? "Browser keyword search differs from OpenSearch keyword ranking" : "Browser keyword search scores about the same as OpenSearch"}</h2>
            <p>On {be.answerable_queries} development queries the in-browser engine scores {f3(be["ndcg@10"])}, against {f3(be["opensearch_bm25_ndcg@10"])} for OpenSearch BM25 in the full local stack. {be.ci_excludes_zero ? "" : "The interval includes zero, so no difference is established."}</p>
            <a href={hashFor("ranking")}>Ranking details <ArrowRightIcon /></a>
          </div>
        </li>
        <li>
          <div className="finding-fig"><strong>{f3(spread)}</strong><span>nDCG@10 spread, full system</span></div>
          <div className="finding-body">
            <h2>{heldDelta.ci_excludes_zero ? "Hybrid ranking scored higher than keyword on held-out queries" : "Hybrid ranking was not shown to be better"}</h2>
            <p>On {held.answerable_queries} held-out queries, keyword scored {f3(held.arms.bm25["ndcg@10"])}, semantic {f3(held.arms.vector["ndcg@10"])} and hybrid {f3(held.arms.hybrid["ndcg@10"])}. {heldDelta.ci_excludes_zero ? "" : "The hybrid-versus-keyword interval includes zero. "}Judgments are AI-assisted and from a single annotator.</p>
            <a href={hashFor("ranking")}>Compare the methods <ArrowRightIcon /></a>
          </div>
        </li>
        <li>
          <div className="finding-fig"><strong>{outage.served_during_outage}</strong><span>results served during an outage</span></div>
          <div className="finding-body">
            <h2>The full system refuses rather than guess</h2>
            <p>While the authority database was offline for 10 seconds, {num(outage.failed)} requests failed closed (HTTP 503) and none returned unverified results. In one node-loss trial, {num(kill.successes)} of {num(kill.requests)} requests succeeded (longest gap {f2(kill.longest_success_gap_s)} s). One machine, short trials: not an availability figure.</p>
            <a href={hashFor("reliability")}>Reliability experiments <ArrowRightIcon /></a>
          </div>
        </li>
        <li>
          <div className="finding-fig"><strong>{num(m.counts.sections)}</strong><span>sections, each with a source</span></div>
          <div className="finding-body">
            <h2>Every result traces back to its source</h2>
            <p>This demo searches {num(m.counts.sections)} sections from {m.counts.documents} pages: {commits}. Each result links to the exact upstream file at its pinned commit.</p>
            <a href={hashFor("sources")}>Sources and provenance <ArrowRightIcon /></a>
          </div>
        </li>
      </ol>
      <p className="small page-foot">Prefer everything on one page? Open the <a href={hashFor("evidence")}>full evidence report</a>.</p>
    </>
  );
}
