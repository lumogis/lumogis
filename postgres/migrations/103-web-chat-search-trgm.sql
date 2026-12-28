-- Migration 103 (LUM-1049): chat search finds words in a member's own chat messages.
-- Relies on pg_trgm from migration 074. Adds btree_gin (contrib, TRUSTED since PG13, so a
-- role that owns the database may create it, as for pg_trgm in 074) so the index can lead
-- with user_id: without it the trigram bitmap holds every member's matching rows and each
-- is rechecked (measured 1.37 s for a frequent word in a 4-member household; 426 ms with
-- the user_id column, LUM-1049 arbitration).
-- An answer's content is written twice (begin_turn, then once when it ends), so the
-- index costs about two index writes per answer. No BEGIN/COMMIT: the runner wraps the file.
-- Idempotent. Not CONCURRENTLY (the runner's transaction forbids it): the build holds a
-- write lock on web_messages and runs before Core serves. Measured on synthetic text:
-- 47.6 s and 250 MB for 160,000 messages (about 0.3 s per 1,000 messages); real
-- English text is smaller. Fail-closed like 074 (LUM-828): if
-- btree_gin cannot be created, this file fails with the HINT below, the runner stops
-- here (later migrations wait) and retries on every boot until an administrator runs
-- the HINT. The stock Postgres image's role can create it.
-- Deleted messages leave dead index entries until (auto)VACUUM removes them.
DO $$
BEGIN
    CREATE EXTENSION IF NOT EXISTS btree_gin;
EXCEPTION
    WHEN insufficient_privilege THEN
        RAISE EXCEPTION
            'migration 103 (chat search) requires the btree_gin extension, '
            'and this role may not create it'
            USING
                DETAIL = 'btree_gin is a trusted extension, so superuser is not required: '
                         'a role that owns the database, or holds CREATE on it, can install it.',
                HINT = 'Run once as an administrator against this database: '
                       'CREATE EXTENSION btree_gin;  -- then restart the orchestrator.';
END
$$;
CREATE INDEX IF NOT EXISTS idx_web_messages_user_content_trgm
    ON web_messages USING GIN (user_id, content gin_trgm_ops);
-- Rollback: DROP INDEX IF EXISTS idx_web_messages_user_content_trgm;
--   (btree_gin is left in place, as 074 leaves pg_trgm.)
