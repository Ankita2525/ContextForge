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
      <span className="rank result-rank" aria-label={`Rank ${hit.rank}`}>#{hit.rank}</span>
      <div className="result-body">
        <div className="top result-tags">
          <span className="badge docs">{repoLabel(hit.repo)}</span>
          <span className="badge">{hit.area}</span>
          <span className="badge ok" title="BM25F score (not a probability; comparable only within this query)">score {f3(hit.score)}</span>
        </div>
        <h3><Segments segs={hit.title} /></h3>
        <div className="path">{hit.path}#{hit.anchor}</div>
        <p className="snippet">
          {hit.snippet.leading ? "… " : ""}<Segments segs={hit.snippet.segments} />{hit.snippet.trailing ? " …" : ""}
        </p>
        <div className="meta">
          <span>Snapshot commit <code>{src ? src.commit.slice(0, 7) : "?"}</code></span>
          <span>Licence {src?.license_spdx ?? "?"}</span>
          <span>Matches {hit.matched} of {knownTerms} query terms</span>
        </div>
        <div className="actions result-actions">
          <SourceLink url={hit.url} />
          <button type="button" className="btn sm secondary" aria-pressed={selected} onClick={onInspect}>
            {selected ? "Inspecting" : "Inspect ranking"} <span aria-hidden="true">↗</span>
          </button>
        </div>
      </div>
    </li>
  );
}
