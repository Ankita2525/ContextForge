-- Reverts 0002. DESTRUCTIVE for the ACL column (dropped). Fails, rolling the whole transaction
-- back, if two corpora already hold the same source_id/source_key (cannot be represented in v1).
UPDATE records SET indexed_version_seq = NULL, indexed_at = NULL;

ALTER TABLE sync_state DROP CONSTRAINT sync_state_pkey;
ALTER TABLE sync_state ADD PRIMARY KEY (source_key);
ALTER TABLE sync_state DROP CONSTRAINT sync_state_corpus_id_shape;
ALTER TABLE sync_state DROP COLUMN corpus_id;

ALTER TABLE records RENAME COLUMN repository_license_url TO license_url;
ALTER TABLE records RENAME COLUMN repository_license_spdx TO license_spdx;

ALTER TABLE records DROP CONSTRAINT records_acl_bounded;
ALTER TABLE records DROP CONSTRAINT records_public_has_no_acl;
ALTER TABLE records DROP COLUMN acl_principals;

DROP INDEX records_source_key_idx;
CREATE INDEX records_source_key_idx ON records (source_key, source_updated_at DESC);

ALTER TABLE records DROP CONSTRAINT records_corpus_id_shape;
ALTER TABLE records DROP CONSTRAINT records_corpus_source_key;
ALTER TABLE records ADD CONSTRAINT records_source_id_key UNIQUE (source_id);
