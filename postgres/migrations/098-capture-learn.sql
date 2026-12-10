-- Migration 098: "Learn from this note" state on captures (LUM-977 step 4).
--
-- Purpose: `learned_at` / `learned_hash` record the last successful Learn and the
-- text it read; `learn_state` and `learn_job_id` track a queued one. The 097
-- trigger lists no learn column, so none of these moves a note's edit time.
-- No FK on `learn_job_id`: a missing job reads as failed.
--
-- Re-run safety: idempotent.
--
-- Rollback (an older Core image runs fine with these columns):
--   ALTER TABLE captures DROP CONSTRAINT IF EXISTS captures_learn_state_chk;
--   ALTER TABLE captures DROP COLUMN IF EXISTS learn_job_id,
--     DROP COLUMN IF EXISTS learn_state, DROP COLUMN IF EXISTS learned_hash,
--     DROP COLUMN IF EXISTS learned_at;
--   Entries a Learn wrote stay (entity_relations rows with evidence_type 'NOTE');
--   an older Core lists them nowhere and never prunes them.

ALTER TABLE captures ADD COLUMN IF NOT EXISTS learned_at   TIMESTAMPTZ;
ALTER TABLE captures ADD COLUMN IF NOT EXISTS learned_hash TEXT;
ALTER TABLE captures ADD COLUMN IF NOT EXISTS learn_state  TEXT;
ALTER TABLE captures ADD COLUMN IF NOT EXISTS learn_job_id BIGINT;

DO $$
BEGIN
  ALTER TABLE captures ADD CONSTRAINT captures_learn_state_chk
    CHECK (learn_state IS NULL OR learn_state IN ('queued', 'learned', 'failed'));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
