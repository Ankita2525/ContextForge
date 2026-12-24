-- Reverts 0004. Drops the outbox (a derived work queue: pending work is rebuilt by
-- `contextforge reconcile`), the lease sequence, the generation column and the revision column.
-- Records, history and checkpoint values are untouched.
DROP TABLE index_outbox;
DROP SEQUENCE index_outbox_lease_seq;
ALTER TABLE sync_state DROP COLUMN revision;
ALTER TABLE records DROP COLUMN indexed_index;
