/** Text analysis shared by the index builder (Node) and the live query path (browser).
 *
 * One implementation, used on both sides, so the terms in the shipped index and the terms of a
 * new query can never drift apart. Documented behaviour (ANALYZER_VERSION 1):
 *
 * 1. Words are runs of letters/digits, joined by underscores (`response_model` is one word).
 * 2. A word that contains underscores or camelCase boundaries yields the whole word AND its parts
 *    (`response_model` -> response_model, response, model; `BackgroundTasks` -> backgroundtasks,
 *    background, tasks), so both an exact identifier and its component words match.
 * 3. Terms are NFKC-normalised and lower-cased; one-character terms (except digits) and terms
 *    longer than 64 characters are dropped; the 33 Lucene English stop words are removed.
 * 4. Purely alphabetic terms longer than two characters are Porter-stemmed (like the OpenSearch
 *    `english` analyzer). Identifiers with digits or underscores are not stemmed.
 */
import { porterStem } from "./porter.ts";

export const ANALYZER_VERSION = 1;
export const MAX_TERM_CHARS = 64;

/** Lucene's default English stop set (`EnglishAnalyzer.ENGLISH_STOP_WORDS_SET`). */
export const STOPWORDS: ReadonlySet<string> = new Set([
  "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "if", "in", "into", "is", "it",
  "no", "not", "of", "on", "or", "such", "that", "the", "their", "then", "there", "these", "they",
  "this", "to", "was", "will", "with",
]);

export type Token = {
  /** the indexed term (stemmed, lower-case) */
  term: string;
  /** span of the ORIGINAL word in the analysed text (for highlighting) */
  start: number;
  end: number;
};

const WORD = /[\p{L}\p{N}]+(?:_[\p{L}\p{N}]+)*/gu;
const CAMEL_1 = /(\p{Ll}|\p{N})(\p{Lu})/gu;
const CAMEL_2 = /(\p{Lu}+)(\p{Lu}\p{Ll})/gu;
const ALPHA = /^[a-z]+$/;

function parts(word: string): string[] {
  return word
    .replace(CAMEL_1, "$1 $2")
    .replace(CAMEL_2, "$1 $2")
    .split(/[_\s]+/)
    .filter(Boolean);
}

function finish(raw: string): string | null {
  const t = raw.normalize("NFKC").toLowerCase();
  if (t.length > MAX_TERM_CHARS) return null;
  if (t.length < 2 && !/^\p{N}$/u.test(t)) return null;
  if (STOPWORDS.has(t)) return null;
  return ALPHA.test(t) && t.length > 2 ? porterStem(t) : t;
}

/** Analyse text into terms with source offsets. Deterministic and side-effect free. */
export function analyze(text: string): Token[] {
  const out: Token[] = [];
  for (const m of text.matchAll(WORD)) {
    const word = m[0];
    const start = m.index ?? 0;
    const end = start + word.length;
    const p = parts(word.normalize("NFKC"));
    const variants = p.length > 1 ? [word, ...p] : [word];
    const seen = new Set<string>();
    for (const v of variants) {
      const t = finish(v);
      if (t !== null && !seen.has(t)) {
        seen.add(t);
        out.push({ term: t, start, end });
      }
    }
  }
  return out;
}

export function analyzeTerms(text: string): string[] {
  return analyze(text).map((t) => t.term);
}

/** Query terms: analysed, de-duplicated and sorted, so scoring is independent of word order. */
export function queryTerms(text: string): string[] {
  return [...new Set(analyzeTerms(text))].sort();
}
