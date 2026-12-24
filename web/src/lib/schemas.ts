import { z } from "zod";

/** Strict parsers for the backend contracts `search/2`, `context/1`, sources, readiness and the
 * error envelope. Anything that does not match is treated as a malformed response (never
 * rendered); unknown extra fields are dropped. */

const str = z.string().max(20000);
const short = z.string().max(2048);
const ts = z.string().max(64).nullable();
const rank = z.number().int().nonnegative().nullable();
const num = z.number().finite().nullable();

export const RankingSchema = z.object({
  lexical_rank: rank,
  lexical_score: num,
  vector_rank: rank,
  vector_score: num,
  fused_score: num,
});
export type Ranking = z.infer<typeof RankingSchema>;

export const VerificationSchema = z.object({
  status: z.literal("verified"),
  verified_at: z.string().max(64),
  semantics: str,
});

export const DegradedSchema = z
  .object({ requested: short, served: short, reason: short })
  .nullable();

export const SearchResultSchema = z.object({
  rank: z.number().int().positive(),
  record_id: short,
  source_id: short,
  source_type: short,
  repo: short.nullable(),
  title: str,
  snippet_html: str,
  score: z.number().finite(),
  ranking: RankingSchema,
  parent_id: short.nullable(),
  path: short.nullable(),
  anchor: short.nullable(),
  sections_in_candidates: z.number().int().nonnegative(),
  rights_status: short.nullable(),
  content_license_spdx: short.nullable(),
  source_url: str,
  source_updated_at: ts,
  indexed_at: ts,
  source_version: short,
  version_seq: z.number().int().positive(),
  repository_license_spdx: short,
  repository_license_url: str,
  attribution: str,
  state: short.nullable(),
  labels: z.array(short).max(64),
});
export type SearchResult = z.infer<typeof SearchResultSchema>;

export const SearchResponseSchema = z.object({
  schema_version: z.literal("search/2"),
  request_id: short,
  scope: z.enum(["public", "sandbox"]),
  retrieval: z.enum(["bm25_lexical", "vector_knn", "hybrid_rrf"]),
  mode_requested: z.enum(["bm25", "vector", "hybrid"]),
  unit: z.enum(["section", "document"]),
  degraded: DegradedSchema,
  rrf_k: z.number().int().positive().nullable(),
  verification: VerificationSchema,
  notes: z.array(short).max(32),
  content_notice: str,
  query_length: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  count: z.number().int().nonnegative(),
  has_more: z.boolean(),
  results_bounded: z.boolean(),
  took_ms: z.number().finite(),
  results: z.array(SearchResultSchema).max(100),
});
export type SearchResponse = z.infer<typeof SearchResponseSchema>;

export const CitationSchema = z.object({
  label: str,
  url: str,
  source_type: short,
  source_id: short,
  document_id: short.nullable(),
  path: short.nullable(),
  anchor: short.nullable(),
  synthetic: z.boolean(),
});

export const EvidenceItemSchema = z.object({
  rank: z.number().int().positive(),
  title: str,
  text: str,
  text_truncated: z.boolean(),
  citation: CitationSchema,
  version_seq: z.number().int().positive(),
  source_version: short,
  ranking: RankingSchema,
  freshness: z.object({
    source_updated_at: ts,
    indexed_at: ts,
    verified_at: z.string().max(64),
  }),
  rights_status: short.nullable(),
  attribution: str,
  estimated_tokens: z.number().int().nonnegative(),
});
export type EvidenceItem = z.infer<typeof EvidenceItemSchema>;

export const ContextResponseSchema = z.object({
  schema_version: z.literal("context/1"),
  request_id: short,
  scope: z.enum(["public", "sandbox"]),
  mode_requested: z.enum(["bm25", "vector", "hybrid"]),
  mode_served: z.enum(["bm25", "vector", "hybrid"]),
  degraded: DegradedSchema,
  verification: VerificationSchema,
  budget: z.object({
    unit: z.literal("estimated_tokens"),
    estimator: str,
    counts: str,
    limit: z.number().int().nonnegative(),
    used: z.number().int().nonnegative(),
    remaining: z.number().int(),
    items_truncated: z.number().int().nonnegative(),
    items_omitted_for_budget: z.number().int().nonnegative(),
  }),
  incomplete: z.boolean(),
  evidence: z.array(EvidenceItemSchema).max(50),
  freshness_semantics: str,
  handling: str,
  content_notice: str,
  took_ms: z.number().finite(),
});
export type ContextResponse = z.infer<typeof ContextResponseSchema>;

export const SourceStatusSchema = z.object({
  source_key: short,
  source_type: short,
  source_url: str,
  repository_license_spdx: short,
  repository_license_url: str,
  attribution: str,
  content_notice: str,
  last_status: short,
  last_attempt_at: ts,
  last_success_at: ts,
  checkpoint_since: short.nullable(),
  checkpoint_resume_after: short.nullable(),
  bootstrap: z.record(z.string(), z.unknown()).nullable(),
  last_error: str.nullable(),
  last_run: z.record(z.string(), z.unknown()),
  rights_status: short,
  snapshot: z.record(z.string(), z.unknown()).nullable(),
});
export type SourceStatus = z.infer<typeof SourceStatusSchema>;

export const SourcesResponseSchema = z.object({
  request_id: short,
  note: str,
  sources: z.array(SourceStatusSchema).max(32),
});
export type SourcesResponse = z.infer<typeof SourcesResponseSchema>;

const check = z.object({ ok: z.boolean(), detail: str });
export const ReadySchema = z.object({
  status: z.enum(["ready", "not_ready"]),
  checks: z.record(z.string(), check),
  capabilities: z.record(z.string(), check),
});
export type Ready = z.infer<typeof ReadySchema>;

export const ErrorEnvelopeSchema = z.object({
  error: z.object({ code: short, message: short, request_id: short }),
});

export const ConfigSchema = z.object({
  sandboxEnabled: z.boolean(),
  profile: z.string().max(32),
});
export type WebConfig = z.infer<typeof ConfigSchema>;
