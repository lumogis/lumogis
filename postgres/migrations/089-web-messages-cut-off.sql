-- Migration 089: remember that an answer hit the model's length limit (LUM-1015)
--
-- An answer the model ended at its length limit (finish_reason "length") stays
-- status 'complete', so it is still sent back to the model and summarised; the Web
-- shows it as cut off and offers Continue. A separate column, not a fifth status:
-- an older Core image refuses an unknown status, so a status value would make every
-- chat holding such an answer fail after `make rollback`, while it ignores a column.
-- Idempotent: safe to run twice.

ALTER TABLE web_messages ADD COLUMN IF NOT EXISTS cut_off BOOLEAN NOT NULL DEFAULT FALSE;

-- Rollback: old Core images ignore the column, so `make rollback` needs no SQL.
-- By hand: ALTER TABLE web_messages DROP COLUMN cut_off;
