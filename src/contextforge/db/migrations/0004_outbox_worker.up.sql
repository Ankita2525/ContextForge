-- Schema v4 (Phase 3): transactional outbox, durable-worker leases, projection bookkeeping and
-- compare-and-swap sync checkpoints. Additive and data-preserving: no record, hash, history row or
-- checkpoint value is modified; migrations 0001-0003 are untouched (checksums verified at startup).

-- 1. Which physical index generation holds the version recorded in indexed_version_seq.
--    Existing rows get NULL = "unknown": it is only set by a verified projection/reconciliation,
--    so old state is never falsely presented as current in a particular generation.
ALTER TABLE records ADD COLUMN indexed_index text;

-- 2. Optimistic-concurrency revision for sync checkpoints (a stale writer can never regress one).
ALTER TABLE sync_state ADD COLUMN revision bigint NOT NULL DEFAULT 0;

-- 3. The outbox. One row = "this record changed at this version; make the index agree".
--    Events carry identity and routing only: no document text, no credentials, no vectors. The
--    worker always re-reads the authority; a stale event's payload could not be trusted anyway.
--    Rows are inserted by the SAME transaction that accepts the record change.
CREATE SEQUENCE index_outbox_lease_seq;

CREATE TABLE index_outbox (
    event_id         bigserial   PRIMARY KEY,
    record_id        uuid        NOT NULL REFERENCES records (record_id),
    corpus_id        text        NOT NULL CHECK (corpus_id ~ '^[a-z0-9][a-z0-9_-]{0,62}$'),
    version_seq      bigint      NOT NULL CHECK (version_seq >= 1),
    reason           text        NOT NULL CHECK (reason IN ('change', 'backfill', 'reconcile')),
    event_type       text        NOT NULL CHECK (event_type IN ('upsert', 'tombstone', 'access_change')),
    status           text        NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'leased', 'done', 'superseded', 'dead')),
    attempts         integer     NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    created_at       timestamptz NOT NULL DEFAULT now(),
    next_attempt_at  timestamptz NOT NULL DEFAULT now(),
    lease_owner      text,
    lease_token      bigint,      -- fencing token: from index_outbox_lease_seq, strictly increasing
    lease_expires_at timestamptz, -- database clock
    claimed_at       timestamptz,
    completed_at     timestamptz,
    last_error_code  text,        -- a short code, never message text from documents
    terminal_reason  text,
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT outbox_identity UNIQUE (record_id, version_seq, reason),
    CONSTRAINT outbox_lease_fields CHECK (
        (status = 'leased') = (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
    ),
    CONSTRAINT outbox_terminal_reason CHECK (
        status NOT IN ('dead', 'superseded') OR terminal_reason IS NOT NULL
    )
);
CREATE INDEX index_outbox_claim_idx ON index_outbox (next_attempt_at, event_id) WHERE status = 'pending';
CREATE INDEX index_outbox_lease_idx ON index_outbox (lease_expires_at) WHERE status = 'leased';
CREATE INDEX index_outbox_record_idx ON index_outbox (record_id, version_seq);
CREATE INDEX index_outbox_dead_idx ON index_outbox (updated_at) WHERE status = 'dead';

-- 4. Bootstrap: every record whose recorded projection is not its current version gets an
--    explicit backfill event (set-based, idempotent via the identity constraint). Records whose
--    projection is already recorded as current are NOT assumed correct: `contextforge reconcile`
--    verifies them against the live index instead of trusting this column.
INSERT INTO index_outbox (record_id, corpus_id, version_seq, reason, event_type)
SELECT record_id, corpus_id, version_seq, 'backfill',
       CASE WHEN tombstoned THEN 'tombstone' ELSE 'upsert' END
FROM records
WHERE indexed_version_seq IS NULL OR indexed_version_seq < version_seq
ON CONFLICT DO NOTHING;
