-- Migration 105: three privacy levels (LUM-1092).
-- Member choice gains 'allow_lookups'; the household lock is removed.
-- Drop every CHECK on the column, whatever its name, so an install whose
-- constraint got another name cannot keep the old two-value CHECK.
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
    CHECK (restriction IN ('inherit', 'allow_lookups', 'local_only'));
DELETE FROM app_settings WHERE key = 'privacy_mode_locked';
-- Rollback (fail closed first, then the old constraint):
--   UPDATE privacy_user_settings SET restriction = 'local_only' WHERE restriction = 'allow_lookups';
--   UPDATE app_settings SET value = 'local_only' WHERE key = 'privacy_mode' AND value = 'allow_lookups';
--   ALTER TABLE privacy_user_settings DROP CONSTRAINT IF EXISTS privacy_user_settings_restriction_check;
--   ALTER TABLE privacy_user_settings ADD CONSTRAINT privacy_user_settings_restriction_check
--       CHECK (restriction IN ('inherit', 'local_only'));
--   DELETE FROM schema_migrations WHERE filename = '105-privacy-levels.sql';
--   The deleted privacy_mode_locked row is not restored: it never changed the policy.
