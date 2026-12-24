-- Reverts 0003. Drops the derived embedding cache (rebuildable) and restores the v2 source_type
-- check. Fails atomically (nothing is changed) if any doc_section record exists: records are
-- authoritative data and are never deleted by a rollback.
DROP TABLE record_embeddings;
ALTER TABLE records DROP CONSTRAINT records_source_type_check;
ALTER TABLE records ADD CONSTRAINT records_source_type_check CHECK (source_type IN ('github_issue'));
