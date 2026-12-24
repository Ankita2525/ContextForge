-- Schema v3 (Phase 2): documentation sections and a derived embedding cache.
-- Additive and data-preserving: no existing row, hash, record_id or checkpoint is touched, and
-- migrations 0001/0002 are intentionally untouched (their checksums are verified at startup).

-- 1. A second record kind: a bounded section of a pinned, license-reviewed documentation page.
ALTER TABLE records DROP CONSTRAINT records_source_type_check;
ALTER TABLE records ADD CONSTRAINT records_source_type_check
    CHECK (source_type IN ('github_issue', 'doc_section'));

-- 2. Derived, rebuildable embedding cache. PostgreSQL stays the authority for the *records*;
--    these rows are a cache of a pure function of (model, record text), keyed so that a changed
--    model or changed input can never be silently reused:
--      * model_key         pins the exact model revision + input recipe (see embeddings.spec)
--      * input_fingerprint SHA-256 over the recipe and the exact text that was embedded
--    Nothing here is authoritative; dropping the table loses only compute time.
CREATE TABLE record_embeddings (
    record_id          uuid        NOT NULL REFERENCES records (record_id) ON DELETE CASCADE,
    model_key          text        NOT NULL,
    input_fingerprint  text        NOT NULL CHECK (length(input_fingerprint) = 64),
    record_version_seq bigint      NOT NULL CHECK (record_version_seq >= 1),
    content_hash       text        NOT NULL CHECK (length(content_hash) = 64),
    dim                integer     NOT NULL CHECK (dim BETWEEN 1 AND 4096),
    vector             bytea       NOT NULL,  -- little-endian float32, L2-normalised
    token_count        integer     NOT NULL CHECK (token_count >= 0),
    truncated          boolean     NOT NULL,  -- input exceeded the model's max tokens
    embedded_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (record_id, model_key),
    CONSTRAINT record_embeddings_vector_size CHECK (octet_length(vector) = dim * 4)
);
CREATE INDEX record_embeddings_model_idx ON record_embeddings (model_key);
