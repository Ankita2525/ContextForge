import type { Ranking } from "./schemas";

export type RrfTerm = { arm: "lexical" | "vector"; rank: number; term: number };

export type RrfBreakdown = {
  k: number;
  terms: RrfTerm[];
  sum: number;
  fused: number;
  /** |sum - fused|: should be ~0; shown so the inspector never hides a mismatch. */
  delta: number;
};

/** Reciprocal rank fusion: score = sum over arms of 1 / (k + rank). Uses ONLY the verified ranks
 * and the k the server reported; raw arm scores are never combined or compared. */
export function rrfBreakdown(r: Ranking, k: number | null): RrfBreakdown | null {
  if (k === null || r.fused_score === null) return null;
  const terms: RrfTerm[] = [];
  if (r.lexical_rank !== null) terms.push({ arm: "lexical", rank: r.lexical_rank, term: 1 / (k + r.lexical_rank) });
  if (r.vector_rank !== null) terms.push({ arm: "vector", rank: r.vector_rank, term: 1 / (k + r.vector_rank) });
  const sum = terms.reduce((a, t) => a + t.term, 0);
  return { k, terms, sum, fused: r.fused_score, delta: Math.abs(sum - r.fused_score) };
}
