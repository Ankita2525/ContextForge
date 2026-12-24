-- Reverts 0005. DESTRUCTIVE for tenants, principals, groups, memberships, sessions and the access
-- audit (all synthetic demo state). Fails atomically while any sandbox record exists: records are
-- authoritative and are never deleted by a rollback.
DROP TABLE access_audit;
DROP TABLE sessions;
DROP TABLE group_members;
DROP TABLE groups;
DROP TABLE principals;
DROP TABLE tenants;
ALTER TABLE records DROP CONSTRAINT records_acl_principals_shape;
DROP FUNCTION cf_acl_principals_valid(text[]);
ALTER TABLE records DROP CONSTRAINT records_only_restricted_has_acl;
ALTER TABLE records DROP CONSTRAINT records_access_model_matches_visibility;
ALTER TABLE records DROP CONSTRAINT records_public_corpus_genuine_sources_only;
ALTER TABLE records DROP CONSTRAINT records_public_visibility_only_in_public_corpus;
ALTER TABLE records DROP CONSTRAINT records_source_type_check;
ALTER TABLE records ADD CONSTRAINT records_source_type_check
    CHECK (source_type IN ('github_issue', 'doc_section'));
ALTER TABLE records DROP CONSTRAINT records_access_model_check;
ALTER TABLE records ADD CONSTRAINT records_access_model_check CHECK (access_model IN ('public'));
ALTER TABLE records DROP CONSTRAINT records_visibility_check;
ALTER TABLE records ADD CONSTRAINT records_visibility_check
    CHECK (visibility IN ('public', 'restricted'));
