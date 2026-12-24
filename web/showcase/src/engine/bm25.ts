/** BM25F ranking over a prebuilt inverted index (Robertson, Zaragoza & Taylor 2004), computed in
 * the browser for every new query. Nothing here is canned: a query is analysed, its postings are
 * scored, and the result is sorted. The same functions build the index at publish time.
 *
 * Score of section d for query terms T (title field weight wT, body weight wB):
 *   tf'(t,d) = wT * tfT / (1 - bT + bT * lenT/avgT)  +  wB * tfB / (1 - bB + bB * lenB/avgB)
 *   score(d) = sum over t in T of  idf(t) * tf'(t,d) / (k1 + tf'(t,d))
 *   idf(t)   = ln(1 + (N - df + 0.5) / (df + 0.5))        (Lucene's BM25 idf)
 * Parameters were fixed a priori to Lucene/OpenSearch defaults (k1 = 1.2, b = 0.75) with a title
 * weight of 2; they were not tuned on any evaluation data. Statistics (N, df, avg lengths) are
 * global, so a filter never changes a section's score, only which sections are listed.
 */
import { analyzeTerms, queryTerms } from "./analyzer.ts";

export type Bm25Params = { k1: number; bTitle: number; bBody: number; wTitle: number; wBody: number };
export const DEFAULT_PARAMS: Readonly<Bm25Params> = { k1: 1.2, bTitle: 0.75, bBody: 0.75, wTitle: 2, wBody: 1 };

/** Runtime index. `postings` maps a term to triples [section, tfTitle, tfBody, ...]. */
export type SearchIndex = {
  n: number;
  postings: Map<string, Int32Array>;
  lenTitle: Int32Array;
  lenBody: Int32Array;
  avgTitle: number;
  avgBody: number;
};

/** The serialisable form (what the artifact stores). */
export type IndexJson = {
  n: number;
  terms: Record<string, number[]>;
  len_title: number[];
  len_body: number[];
};

export function buildIndexJson(sections: ReadonlyArray<{ title: string; content: string }>): IndexJson {
  const post = new Map<string, number[]>();
  const lenTitle: number[] = [];
  const lenBody: number[] = [];
  sections.forEach((s, doc) => {
    const title = analyzeTerms(s.title);
    const body = analyzeTerms(s.content);
    lenTitle.push(title.length);
    lenBody.push(body.length);
    const tf = new Map<string, [number, number]>();
    for (const t of title) (tf.get(t) ?? tf.set(t, [0, 0]).get(t)!)[0]++;
    for (const t of body) (tf.get(t) ?? tf.set(t, [0, 0]).get(t)!)[1]++;
    for (const [t, [a, b]] of tf) {
      const list = post.get(t) ?? [];
      list.push(doc, a, b);
      post.set(t, list);
    }
  });
  const terms: Record<string, number[]> = {};
  for (const t of [...post.keys()].sort()) terms[t] = post.get(t) as number[];
  return { n: sections.length, terms, len_title: lenTitle, len_body: lenBody };
}

export function toSearchIndex(j: IndexJson): SearchIndex {
  const postings = new Map<string, Int32Array>();
  // Object.entries (not property lookup): terms such as "constructor" or "__proto__" are data.
  for (const [t, list] of Object.entries(j.terms)) postings.set(t, Int32Array.from(list));
  const avg = (a: number[]) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : 0);
  return {
    n: j.n,
    postings,
    lenTitle: Int32Array.from(j.len_title),
    lenBody: Int32Array.from(j.len_body),
    avgTitle: avg(j.len_title),
    avgBody: avg(j.len_body),
  };
}

export const idf = (n: number, df: number): number => Math.log(1 + (n - df + 0.5) / (df + 0.5));

function tfPrime(ix: SearchIndex, p: Bm25Params, doc: number, tfT: number, tfB: number): number {
  const lt = ix.lenTitle[doc] ?? 0;
  const lb = ix.lenBody[doc] ?? 0;
  const nt = ix.avgTitle > 0 ? 1 - p.bTitle + (p.bTitle * lt) / ix.avgTitle : 1;
  const nb = ix.avgBody > 0 ? 1 - p.bBody + (p.bBody * lb) / ix.avgBody : 1;
  return (p.wTitle * tfT) / nt + (p.wBody * tfB) / nb;
}

export type Hit = { doc: number; score: number; matched: number };
export type SearchOutcome = {
  /** analysed, de-duplicated, sorted query terms */
  terms: string[];
  /** terms that occur in at least one section / that occur in none */
  known: string[];
  unknown: string[];
  /** exact number of sections matching at least one term and passing the filter */
  total: number;
  hits: Hit[];
};

export type SearchOptions = {
  filter?: (doc: number) => boolean;
  limit?: number;
  offset?: number;
  params?: Bm25Params;
};

export function search(ix: SearchIndex, query: string, opts: SearchOptions = {}): SearchOutcome {
  const p = opts.params ?? DEFAULT_PARAMS;
  const terms = queryTerms(query);
  const scores = new Float64Array(ix.n);
  const matched = new Uint16Array(ix.n);
  const known: string[] = [];
  const unknown: string[] = [];
  for (const t of terms) {
    const list = ix.postings.get(t);
    if (!list || list.length === 0) {
      unknown.push(t);
      continue;
    }
    known.push(t);
    const w = idf(ix.n, list.length / 3);
    for (let i = 0; i < list.length; i += 3) {
      const d = list[i] as number;
      const tp = tfPrime(ix, p, d, list[i + 1] as number, list[i + 2] as number);
      scores[d] = (scores[d] as number) + (w * tp) / (p.k1 + tp);
      matched[d] = (matched[d] as number) + 1;
    }
  }
  const idx: number[] = [];
  for (let d = 0; d < ix.n; d++) if ((matched[d] as number) > 0 && (!opts.filter || opts.filter(d))) idx.push(d);
  idx.sort((a, b) => (scores[b] as number) - (scores[a] as number) || a - b);
  const off = opts.offset ?? 0;
  const lim = opts.limit ?? 10;
  const hits = idx.slice(off, off + lim).map((d) => ({ doc: d, score: scores[d] as number, matched: matched[d] as number }));
  return { terms, known, unknown, total: idx.length, hits };
}

export type TermContribution = {
  term: string;
  df: number;
  idf: number;
  tfTitle: number;
  tfBody: number;
  tfPrime: number;
  contribution: number;
};

/** Per-term breakdown of one section's score; the contributions sum to ``search``'s score. */
export function explain(ix: SearchIndex, query: string, doc: number, params: Bm25Params = DEFAULT_PARAMS) {
  const rows: TermContribution[] = [];
  for (const t of queryTerms(query)) {
    const list = ix.postings.get(t);
    if (!list) continue;
    for (let i = 0; i < list.length; i += 3) {
      if (list[i] !== doc) continue;
      const tfT = list[i + 1] as number;
      const tfB = list[i + 2] as number;
      const tp = tfPrime(ix, params, doc, tfT, tfB);
      const w = idf(ix.n, list.length / 3);
      rows.push({ term: t, df: list.length / 3, idf: w, tfTitle: tfT, tfBody: tfB, tfPrime: tp, contribution: (w * tp) / (params.k1 + tp) });
    }
  }
  return {
    rows,
    score: rows.reduce((s, r) => s + r.contribution, 0),
    lenTitle: ix.lenTitle[doc] ?? 0,
    lenBody: ix.lenBody[doc] ?? 0,
    avgTitle: ix.avgTitle,
    avgBody: ix.avgBody,
    n: ix.n,
  };
}
