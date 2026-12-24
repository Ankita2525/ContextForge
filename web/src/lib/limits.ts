/** Client-side mirrors of the API's request bounds (the API remains the authority and rejects
 * anything out of range with 422). Keeping them here lets the UI prevent most invalid requests. */
export const LIMITS = {
  maxQueryChars: 256,
  pageSize: 10,
  maxWindow: 100, // offset + limit
  maxLimit: 50,
  budgetMin: 64,
  budgetMax: 8000,
  budgetDefault: 2000,
  itemsMin: 1,
  itemsMax: 20,
  itemsDefault: 5,
  contextByteCap: 65536,
  tokenPattern: /^cfs_[A-Za-z0-9_-]{43}$/,
} as const;

export const MODES = ["bm25", "vector", "hybrid"] as const;
export type Mode = (typeof MODES)[number];
export const UNITS = ["section", "document"] as const;
export type Unit = (typeof UNITS)[number];
export const SOURCE_TYPES = ["github_issue", "doc_section"] as const;
export type SourceType = (typeof SOURCE_TYPES)[number];
export const STATES = ["open", "closed"] as const;

export const MODE_INFO: Record<Mode, { label: string; short: string; definition: string }> = {
  bm25: {
    label: "Keyword",
    short: "BM25",
    definition: "Lexical BM25 over titles and text: best when you know the exact terms.",
  },
  vector: {
    label: "Semantic",
    short: "Vector",
    definition: "Nearest-neighbour search over local embeddings: matches meaning, not wording.",
  },
  hybrid: {
    label: "Hybrid",
    short: "Hybrid",
    definition: "Keyword and semantic rankings merged with reciprocal rank fusion (RRF).",
  },
};

export const REPO_PATTERN = /^[a-z0-9._-]{1,100}\/[a-z0-9._-]{1,100}$/;
