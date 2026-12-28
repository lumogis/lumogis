-- Migration 116: a member may choose "Online AI, cleaned" (LUM-1125).
-- Only the allowed values change; no stored choice is touched.
-- Drop every CHECK on the column, whatever its name, as migration 105 does.
DO $$
DECLARE c record;
BEGIN
    FOR c IN
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'privacy_user_settings'::regclass
          AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%restriction%'
    LOOP
        EXECUTE format('ALTER TABLE privacy_user_settings DROP CONSTRAINT %I', c.conname);
    END LOOP;
END $$;
ALTER TABLE privacy_user_settings
    ADD CONSTRAINT privacy_user_settings_restriction_check
    CHECK (restriction IN ('inherit', 'allow_cleaned', 'allow_lookups', 'local_only'));
-- Rollback (fail closed first, then the old constraint). Needed before going back to a
-- version older than migration 105: that Core reads a member choice it does not know as
-- "no limit of their own". Newer ones read it as Local only.
--   UPDATE privacy_user_settings SET restriction = 'local_only' WHERE restriction = 'allow_cleaned';
--   UPDATE app_settings SET value = 'local_only' WHERE key = 'privacy_mode' AND value = 'allow_cleaned';
--   ALTER TABLE privacy_user_settings DROP CONSTRAINT IF EXISTS privacy_user_settings_restriction_check;
--   ALTER TABLE privacy_user_settings ADD CONSTRAINT privacy_user_settings_restriction_check
--       CHECK (restriction IN ('inherit', 'allow_lookups', 'local_only'));
--   DELETE FROM app_settings WHERE key = 'privacy_cleaned_offer_answered';
--   DELETE FROM schema_migrations WHERE filename = '116-cleaned-privacy-level.sql';
