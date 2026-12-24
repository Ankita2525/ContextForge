import type { Segment } from "../engine/snippet.ts";

/** Segments are data (text + mark flag) rendered as text nodes: nothing from a document is HTML. */
export function Segments({ segs }: { segs: Segment[] }) {
  return (
    <>
      {segs.map((s, i) => (s.mark ? <mark key={i}>{s.text}</mark> : <span key={i}>{s.text}</span>))}
    </>
  );
}
