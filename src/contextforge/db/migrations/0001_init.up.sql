-- ContextForge schema v1. PostgreSQL is the authority for normalized source state.
-- OpenSearch is a derived projection of `records` and can always be rebuilt from it.

CREATE TABLE records (
    record_id           uuid        PRIMARY KEY,                 -- UUIDv5(source_id): deterministic
    source_id           text        NOT NULL UNIQUE,             -- natural key, e.g. github_issue:fastapi/fastapi#1
    source_key          text        NOT NULL,                    -- sync unit, e.g. github:fastapi/fastapi
    source_type         text        NOT NULL CHECK (source_type IN ('github_issue')),
    source_url          text        NOT NULL CHECK (source_url LIKE 'https://%'),
    title               text        NOT NULL,
    content             text        NOT NULL,                    -- bounded, sanitized excerpt (not full source text)
    content_hash        text        NOT NULL CHECK (length(content_hash) = 64),
    source_updated_at   timestamptz,                             -- nullable: not every source has one
    source_version      text        NOT NULL,                    -- opaque, source-defined
    version_seq         bigint      NOT NULL CHECK (version_seq >= 1),  -- per-record, +1 per accepted version
    tombstoned          boolean     NOT NULL DEFAULT false,
    tombstoned_at       timestamptz,
    corpus_id           text        NOT NULL,
    visibility          text        NOT NULL CHECK (visibility IN ('public', 'restricted')),
    access_model        text        NOT NULL CHECK (access_model IN ('public')),
    license_spdx        text        NOT NULL,
    license_url         text        NOT NULL,
    attribution         text        NOT NULL,
    extra               jsonb       NOT NULL DEFAULT '{}'::jsonb,
    schema_version      integer     NOT NULL,
    ingested_at         timestamptz NOT NULL DEFAULT now(),      -- first time this record was seen
    updated_locally_at  timestamptz NOT NULL DEFAULT now(),      -- last accepted version
    indexed_at          timestamptz,                             -- last successful projection to the search index
    indexed_version_seq bigint,                                  -- version_seq that projection carried
    CONSTRAINT public_corpus_is_public CHECK (corpus_id <> 'public' OR visibility = 'public')
);

CREATE INDEX records_source_key_idx ON records (source_key, source_updated_at DESC);
CREATE INDEX records_pending_projection_idx ON records (version_seq)
    WHERE indexed_version_seq IS NULL OR indexed_version_seq < version_seq;

-- Hash-only history of accepted versions (no content retained beyond the current row).
CREATE TABLE record_versions (
    record_id         uuid        NOT NULL REFERENCES records (record_id),
    version_seq       bigint      NOT NULL,
    source_version    text        NOT NULL,
    source_updated_at timestamptz,
    content_hash      text        NOT NULL,
    tombstone         boolean     NOT NULL DEFAULT false,
    recorded_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (record_id, version_seq)
);

-- Same source version arriving with a different payload: surfaced, never silently accepted.
CREATE TABLE record_conflicts (
    id             bigserial   PRIMARY KEY,
    record_id      uuid        NOT NULL REFERENCES records (record_id),
    source_version text        NOT NULL,
    existing_hash  text        NOT NULL,
    incoming_hash  text        NOT NULL,
    detected_at    timestamptz NOT NULL DEFAULT now()
);

-- Per-source checkpoint and last-run status (freshness / provenance reporting).
CREATE TABLE sync_state (
    source_key       text        PRIMARY KEY,
    source_type      text        NOT NULL,
    checkpoint       jsonb       NOT NULL DEFAULT '{}'::jsonb,
    last_attempt_at  timestamptz,
    last_success_at  timestamptz,                    -- complete, successful run
    last_status      text        NOT NULL DEFAULT 'never'
                     CHECK (last_status IN ('never', 'ok', 'partial', 'rate_limited', 'failed')),
    last_error       text,
    last_run         jsonb       NOT NULL DEFAULT '{}'::jsonb,
    updated_at       timestamptz NOT NULL DEFAULT now()
);
