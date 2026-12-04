-- Migration 093: thinking and steps of an answer (LUM-1013)
--
-- Separate columns, never content: every reader that feeds summaries, memory, the
-- knowledge graph, continue seeds or history reads content only. Idempotent.
ALTER TABLE web_messages ADD COLUMN IF NOT EXISTS thinking TEXT NULL;
ALTER TABLE web_messages ADD COLUMN IF NOT EXISTS steps JSONB NULL;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'web_messages_thinking_len') THEN
    ALTER TABLE web_messages ADD CONSTRAINT web_messages_thinking_len
      CHECK (thinking IS NULL OR char_length(thinking) <= 32001);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'web_messages_steps_array') THEN
    ALTER TABLE web_messages ADD CONSTRAINT web_messages_steps_array
      CHECK (steps IS NULL OR (jsonb_typeof(steps) = 'array' AND jsonb_array_length(steps) <= 20));
  END IF;
END $$;
-- Rollback: older Core images ignore both columns; `make rollback` needs no SQL.
-- By hand: ALTER TABLE web_messages DROP CONSTRAINT IF EXISTS web_messages_steps_array,
--   DROP CONSTRAINT IF EXISTS web_messages_thinking_len, DROP COLUMN steps, DROP COLUMN thinking;
