-- Schema v2: corpus-scoped identity, reserved ACL metadata, repository-level licence naming.
-- Additive and data-preserving: every existing row belongs to the 'public' corpus (the only
-- corpus Phase 1 can write), keeps its record_id (the public-corpus ID derivation is unchanged,
-- see domain.make_record_id) and keeps its content_hash (empty ACL is omitted from the hash).
-- Migration 0001 is intentionally untouched (its checksum is verified at startup).

-- 1. Identity is (corpus_id, source_id), not source_id alone.
ALTER TABLE records DROP CONSTRAINT records_source_id_key;
ALTER TABLE records ADD CONSTRAINT records_corpus_source_key UNIQUE (corpus_id, source_id);
ALTER TABLE records ADD CONSTRAINT records_corpus_id_shape
    CHECK (corpus_id ~ '^[a-z0-9][a-z0-9_-]{0,62}$');

DROP INDEX records_source_key_idx;
CREATE INDEX records_source_key_idx ON records (corpus_id, source_key, source_updated_at DESC);

-- 2. Explicit ACL principals (canonical sorted 'user:<id>' / 'group:<id>'). Reserved: nothing in
--    Phase 1 evaluates them; public records must have none.
ALTER TABLE records ADD COLUMN acl_principals text[] NOT NULL DEFAULT '{}';
ALTER TABLE records ADD CONSTRAINT records_public_has_no_acl
    CHECK (visibility <> 'public' OR cardinality(acl_principals) = 0);
ALTER TABLE records ADD CONSTRAINT records_acl_bounded CHECK (cardinality(acl_principals) <= 64);

-- 3. The licence columns describe the *repository*, not the rights in a user-contributed issue.
ALTER TABLE records RENAME COLUMN license_spdx TO repository_license_spdx;
ALTER TABLE records RENAME COLUMN license_url TO repository_license_url;

-- 4. Sync checkpoints are scoped by corpus as well.
ALTER TABLE sync_state ADD COLUMN corpus_id text NOT NULL DEFAULT 'public';
ALTER TABLE sync_state ADD CONSTRAINT sync_state_corpus_id_shape
    CHECK (corpus_id ~ '^[a-z0-9][a-z0-9_-]{0,62}$');
ALTER TABLE sync_state DROP CONSTRAINT sync_state_pkey;
ALTER TABLE sync_state ADD PRIMARY KEY (corpus_id, source_key);

-- 5. Projections written under schema v1 predate the new index mapping: mark them pending so
--    the next `index sync` re-projects them into the v2 index (the index is derived data).
UPDATE records SET indexed_version_seq = NULL, indexed_at = NULL;
