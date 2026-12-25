import type { ReactNode } from "react";
import { type Page, hashFor } from "../lib";

const TABS: Array<[Page, string]> = [
  ["workspace", "Summary"], ["ranking", "Ranking"], ["reliability", "Reliability"], ["sources", "Sources"], ["evidence", "Full report"],
];

/** Secondary navigation shared by every evidence page. */
export function EvidenceTabs({ current }: { current: Page }) {
  return (
    <nav className="subnav" aria-label="Evidence sections">
      {TABS.map(([page, label]) => <a key={page} href={hashFor(page)} aria-current={current === page ? "page" : undefined}>{label}</a>)}
    </nav>
  );
}

export function PageIntro({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <header className="page-intro" aria-labelledby={id}>
      <h1 id={id}>{title}</h1>
      <p className="page-lede">{children}</p>
    </header>
  );
}

/** Detail that stays in the page (and in the DOM) but out of the first view. */
export function Fold({ summary, open, children }: { summary: string; open?: boolean; children: ReactNode }) {
  return (
    <details className="fold" open={open}>
      <summary>{summary}</summary>
      <div className="fold-body">{children}</div>
    </details>
  );
}

/** Horizontal bars on a shared zero baseline. Native <meter>, each named by its visible label. */
export function Bars({ idPrefix, rows, max = 1, format }: {
  idPrefix: string; rows: Array<{ key: string; label: string; value: number }>; max?: number; format: (n: number) => string;
}) {
  return (
    <div className="bars">
      {rows.map((r) => (
        <div className="benchmark-row" key={r.key}>
          <label htmlFor={`${idPrefix}-${r.key}`}>{r.label}</label>
          <meter id={`${idPrefix}-${r.key}`} value={r.value} min={0} max={max} />
          <span>{format(r.value)}</span>
        </div>
      ))}
    </div>
  );
}
