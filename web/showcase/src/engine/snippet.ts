/** Query-aware snippets. Output is data (text + mark flags); the UI renders it as text nodes, so
 * nothing from a document is ever interpreted as HTML. */
import { analyze } from "./analyzer.ts";

export type Segment = { text: string; mark: boolean };
export type Snippet = { segments: Segment[]; leading: boolean; trailing: boolean };

const flat = (s: string) => s.replace(/\s+/g, " ");

/** Mark the words of ``text`` whose analysed terms are in ``terms`` (used for titles). */
export function highlight(text: string, terms: ReadonlySet<string>): Segment[] {
  const ranges = markedRanges(text, terms);
  return slice(text, ranges, 0, text.length);
}

function markedRanges(text: string, terms: ReadonlySet<string>): Array<[number, number]> {
  const r: Array<[number, number]> = [];
  for (const tok of analyze(text)) {
    if (!terms.has(tok.term)) continue;
    const last = r[r.length - 1];
    if (last && tok.start <= last[1] && tok.end >= last[0]) {
      last[0] = Math.min(last[0], tok.start);
      last[1] = Math.max(last[1], tok.end);
    } else if (!last || tok.start >= last[1]) r.push([tok.start, tok.end]);
  }
  return r;
}

function slice(text: string, ranges: Array<[number, number]>, from: number, to: number): Segment[] {
  const segs: Segment[] = [];
  let at = from;
  for (const [a, b] of ranges) {
    if (b <= from || a >= to) continue;
    const s = Math.max(a, from);
    const e = Math.min(b, to);
    if (s > at) segs.push({ text: flat(text.slice(at, s)), mark: false });
    segs.push({ text: flat(text.slice(s, e)), mark: true });
    at = e;
  }
  if (at < to) segs.push({ text: flat(text.slice(at, to)), mark: false });
  return segs.filter((s) => s.text.length > 0);
}

/** Pick the ~``max``-character window of ``content`` that contains the most matched characters. */
export function buildSnippet(content: string, terms: ReadonlySet<string>, max = 260): Snippet {
  const ranges = markedRanges(content, terms);
  let start = 0;
  if (ranges.length) {
    let best = -1;
    for (const [a] of ranges) {
      const from = Math.max(0, a - 40);
      const to = from + max;
      const score = ranges.reduce((s, [x, y]) => s + Math.max(0, Math.min(y, to) - Math.max(x, from)), 0);
      if (score > best) {
        best = score;
        start = from;
      }
    }
  }
  // snap to word boundaries so the window never starts or ends inside a word
  if (start > 0) {
    const sp = content.indexOf(" ", start);
    const nl = content.indexOf("\n", start);
    const cut = [sp, nl].filter((i) => i >= 0 && i - start < 24).sort((x, y) => x - y)[0];
    start = cut === undefined ? start : cut + 1;
  }
  let end = Math.min(content.length, start + max);
  if (end < content.length) {
    const back = Math.max(content.lastIndexOf(" ", end), content.lastIndexOf("\n", end));
    if (back > start + max * 0.6) end = back;
  }
  return { segments: slice(content, ranges, start, end), leading: start > 0, trailing: end < content.length };
}
