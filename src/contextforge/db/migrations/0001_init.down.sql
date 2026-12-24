-- Rollback for 0001: destroys all ContextForge authority data. Rebuildable only by re-ingesting.
DROP TABLE IF EXISTS sync_state;
DROP TABLE IF EXISTS record_conflicts;
DROP TABLE IF EXISTS record_versions;
DROP TABLE IF EXISTS records;
