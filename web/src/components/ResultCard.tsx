import type { MouseEvent } from "react";
import { formatUtc } from "@/lib/format";
import type { SearchResult } from "@/lib/schemas";
import { Snippet } from "./Snippet";
import { SourceLink } from "./SourceLink";

export function typeBadge(r: Pick<SearchResult, "source_type">) {
  if (r.source_type === "doc_section") return <span className="badge docs">Documentation</span>;
  if (r.source_type === "github_issue") return <span className="badge issue" title="Public GitHub issue excerpt: local-only, not cleared for republication">Issue · local-only</span>;
  if (r.source_type.startsWith("sandbox_")) return <span className="badge synthetic">Synthetic sandbox</span>;
  return <span className="badge">{r.source_type}</span>;
}

export function ResultCard({ r, selected, onInspect }: { r: SearchResult; selected: boolean; onInspect: (event: MouseEvent<HTMLButtonElement>) => void }) {
  return (
    <li className={`card search-result${selected ? " selected" : ""}`} data-testid="result">
      <span className="rank result-rank" aria-label={`Rank ${r.rank}`}>#{r.rank}</span>
      <div className="result-body">
      <div className="top result-tags">
        {typeBadge(r)}
        {r.repo ? <span className="badge">{r.repo}</span> : null}
        {r.state ? <span className="badge">{r.state}</span> : null}
      </div>
      <h3>{r.title || "(untitled)"}</h3>
      {r.path ? <div className="path">{r.path}{r.anchor ? `#${r.anchor}` : ""}</div> : null}
      <Snippet html={r.snippet_html} />
      <div className="meta">
        <span>Source updated <time dateTime={r.source_updated_at ?? undefined}>{formatUtc(r.source_updated_at)}</time></span>
        <span>Indexed <time dateTime={r.indexed_at ?? undefined}>{formatUtc(r.indexed_at)}</time></span>
        <span>Version {r.version_seq}</span>
      </div>
      <div className="actions result-actions">
        <SourceLink url={r.source_url} />
        <button type="button" className="btn sm secondary" aria-pressed={selected} onClick={onInspect}>
          {selected ? "Inspecting" : "Inspect ranking"} <span aria-hidden="true">↗</span>
        </button>
      </div>
      </div>
    </li>
  );
}
