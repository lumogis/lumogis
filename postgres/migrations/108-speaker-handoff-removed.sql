-- LUM-1120: speakers no longer hand questions to a phone. Drops what only the hand-off used
-- (migration 107, unreleased). Approvals (kind 'action') keep their columns, including
-- claimed_by / claimed_at, which approve() uses. Idempotent; the runner wraps it in a transaction.

DELETE FROM speaker_requests WHERE kind = 'answer';
ALTER TABLE speaker_requests DROP CONSTRAINT IF EXISTS speaker_requests_kind_check;
ALTER TABLE speaker_requests ADD CONSTRAINT speaker_requests_kind_check CHECK (kind = 'action');
ALTER TABLE speaker_requests
    DROP COLUMN IF EXISTS question,
    DROP COLUMN IF EXISTS conversation_id,
    DROP COLUMN IF EXISTS read_aloud_until,
    DROP COLUMN IF EXISTS read_aloud_at;

ALTER TABLE house_speakers
    DROP COLUMN IF EXISTS member_ids,
    DROP COLUMN IF EXISTS personal_read_aloud;

ALTER TABLE speaker_conversations DROP COLUMN IF EXISTS handed_off_seq;

DROP TABLE IF EXISTS speaker_member_prefs;

-- Rollback (on a database that needs the LUM-907 hand-off back, with its code):
--   re-run the matching column and table definitions of 107-house-speakers.sql
--   (ALTER TABLE … ADD COLUMN …; CREATE TABLE speaker_member_prefs …), restore the
--   kind CHECK to IN ('answer','action'), then
--   DELETE FROM schema_migrations WHERE filename = '108-speaker-handoff-removed.sql';
