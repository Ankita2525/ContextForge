-- Schema v5 (Phase 4): tenants, principals, groups, memberships, demo sessions, access audit and
-- the record-level constraints that keep synthetic sandbox data out of the real public corpus.
-- Additive: no existing row is modified (every existing record is public, so every new constraint
-- is already satisfied). Migrations 0001-0004 are untouched (checksums verified at startup).

-- 0. Safety: no Phase 1-4 workflow ever stores a restricted record under the old placeholder access
--    model ('public'), and rewriting it would break its content hash. If one exists (hand-made data),
--    refuse atomically instead of guessing.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM records WHERE visibility <> 'public') THEN
        RAISE EXCEPTION 'migration 0005 refused: restricted records exist under the legacy access model; resolve them first'
            USING ERRCODE = 'check_violation';
    END IF;
END $$;

-- 1. Three visibility levels and three access models; sandbox source types. A record is public
--    ONLY in the reserved `public` corpus, and the reserved corpus holds ONLY genuine source types.
ALTER TABLE records DROP CONSTRAINT records_visibility_check;
ALTER TABLE records ADD CONSTRAINT records_visibility_check
    CHECK (visibility IN ('public', 'tenant', 'restricted'));
ALTER TABLE records DROP CONSTRAINT records_access_model_check;
ALTER TABLE records ADD CONSTRAINT records_access_model_check
    CHECK (access_model IN ('public', 'tenant', 'acl'));
ALTER TABLE records DROP CONSTRAINT records_source_type_check;
ALTER TABLE records ADD CONSTRAINT records_source_type_check CHECK (source_type IN
    ('github_issue', 'doc_section', 'sandbox_doc', 'sandbox_ticket', 'sandbox_message'));
ALTER TABLE records ADD CONSTRAINT records_public_visibility_only_in_public_corpus
    CHECK (visibility <> 'public' OR corpus_id = 'public');
ALTER TABLE records ADD CONSTRAINT records_public_corpus_genuine_sources_only
    CHECK (corpus_id <> 'public' OR source_type IN ('github_issue', 'doc_section'));
ALTER TABLE records ADD CONSTRAINT records_access_model_matches_visibility CHECK (
    (visibility = 'public' AND access_model = 'public')
 OR (visibility = 'tenant' AND access_model = 'tenant')
 OR (visibility = 'restricted' AND access_model = 'acl'));
ALTER TABLE records ADD CONSTRAINT records_only_restricted_has_acl
    CHECK (visibility = 'restricted' OR cardinality(acl_principals) = 0);
-- Defence in depth for ACL strings: each must be `user:<id>` or `group:<id>` (same shape as the
-- application validator), so a malformed principal cannot be stored even by a bypassing writer.
CREATE FUNCTION cf_acl_principals_valid(p text[]) RETURNS boolean
    LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
    AS $$ SELECT NOT EXISTS (
        SELECT 1 FROM unnest(p) AS x WHERE x !~ '^(user|group):[a-z0-9][a-z0-9._-]{0,127}$') $$;
ALTER TABLE records ADD CONSTRAINT records_acl_principals_shape
    CHECK (cf_acl_principals_valid(acl_principals));

-- 2. Tenants. A tenant IS a corpus: its records live in corpus_id = tenant_id. Always synthetic in
--    this phase (no real customer, employee or company data exists anywhere in this project).
CREATE TABLE tenants (
    tenant_id    text        PRIMARY KEY
                 CHECK (tenant_id ~ '^[a-z0-9][a-z0-9_-]{0,62}$' AND tenant_id <> 'public'),
    display_name text        NOT NULL,
    synthetic    boolean     NOT NULL DEFAULT true CHECK (synthetic),
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- 3. Principals and groups are scoped to ONE tenant by their primary key; every reference to
--    them carries the tenant, so a cross-tenant grant is not representable.
CREATE TABLE principals (
    tenant_id    text        NOT NULL REFERENCES tenants (tenant_id),
    principal_id text        NOT NULL CHECK (principal_id ~ '^[a-z0-9][a-z0-9._-]{0,127}$'),
    display_name text        NOT NULL,
    active       boolean     NOT NULL DEFAULT true,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, principal_id)
);
CREATE TABLE groups (
    tenant_id    text        NOT NULL REFERENCES tenants (tenant_id),
    group_id     text        NOT NULL CHECK (group_id ~ '^[a-z0-9][a-z0-9._-]{0,127}$'),
    display_name text        NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, group_id)
);
-- Membership history: a row is current while revoked_at IS NULL. Changes take effect at the next
-- verification with no reindexing (access is evaluated from these rows, never from the index).
CREATE TABLE group_members (
    tenant_id    text        NOT NULL,
    group_id     text        NOT NULL,
    principal_id text        NOT NULL,
    added_at     timestamptz NOT NULL DEFAULT now(),
    revoked_at   timestamptz,
    PRIMARY KEY (tenant_id, group_id, principal_id, added_at),
    FOREIGN KEY (tenant_id, group_id) REFERENCES groups (tenant_id, group_id),
    FOREIGN KEY (tenant_id, principal_id) REFERENCES principals (tenant_id, principal_id),
    CHECK (revoked_at IS NULL OR revoked_at >= added_at)
);
CREATE UNIQUE INDEX group_members_current_idx
    ON group_members (tenant_id, group_id, principal_id) WHERE revoked_at IS NULL;
CREATE INDEX group_members_principal_idx
    ON group_members (tenant_id, principal_id) WHERE revoked_at IS NULL;

-- 4. DEMO-ONLY sessions. The bearer token is 256 random bits shown once to the operator; only its
--    SHA-256 is stored. TTL is bounded by a constraint, not just by application code.
CREATE TABLE sessions (
    session_id   uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    token_hash   text        NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    tenant_id    text        NOT NULL,
    principal_id text        NOT NULL,
    issued_at    timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    revoked_at   timestamptz,
    label        text,
    issued_by    text        NOT NULL DEFAULT 'operator-cli',
    FOREIGN KEY (tenant_id, principal_id) REFERENCES principals (tenant_id, principal_id),
    CHECK (expires_at > issued_at),
    CHECK (expires_at <= issued_at + interval '24 hours')
);
CREATE INDEX sessions_principal_idx ON sessions (tenant_id, principal_id);

-- 5. Audit of access-control changes made through the operator tooling. No tokens, no content.
CREATE TABLE access_audit (
    event_id     bigserial   PRIMARY KEY,
    at           timestamptz NOT NULL DEFAULT now(),
    actor        text        NOT NULL,
    action       text        NOT NULL,
    tenant_id    text,
    principal_id text,
    detail       text        -- short, non-sensitive (a group or session ID, never a token)
);
