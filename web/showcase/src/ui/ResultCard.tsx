import type { HitView } from "../engine/core.ts";
import type { Manifest } from "../engine/artifact.ts";
import { f3, repoLabel } from "../lib";
import { Segments } from "./Segments";
import { SourceLink } from "./SourceLink";

export function ResultCard({ hit, manifest, selected, onInspect, knownTerms }: {
  hit: HitView; manifest: Manifest; selected: boolean; onInspect: () => void; knownTerms: number;
}) {
  const src = manifest.sources.find((s) => s.repo === hit.repo);
  return (
    <li className={`card search-result${selected ? " selected" : ""}`} data-testid="result" data-sid={hit.sid}>
      <div className="result-top">
        <span className="rank" aria-label={`Rank ${hit.rank}`}>#{hit.rank}</span>
        <span className="result-source">{repoLabel(hit.repo)}</span>
        <span className="result-area">{hit.area}</span>
        <span className="result-score" title="BM25F score (not a probability; comparable only within this query)">score {f3(hit.score)}</span>
      </div>
      <h3><Segments segs={hit.title} /></h3>
      <div className="path">{hit.path}#{hit.anchor}</div>
      <p className="snippet">
        {hit.snippet.leading ? "… " : ""}<Segments segs={hit.snippet.segments} />{hit.snippet.trailing ? " …" : ""}
      </p>
      <div className="result-foot">
        <SourceLink url={hit.url} />
        <button type="button" className="btn sm secondary inspect-btn" aria-pressed={selected} onClick={onInspect}>Inspect ranking</button>
        <span className="meta">
          <span>Matches {hit.matched} of {knownTerms} query terms</span>
          <span>{src?.license_spdx ?? "?"} · commit <code>{src ? src.commit.slice(0, 7) : "?"}</code></span>
        </span>
      </div>
    </li>
  );
}
