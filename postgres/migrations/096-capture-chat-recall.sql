-- Migration 096: every capture is a note that chat can use (LUM-977 step 2a).
--
-- Purpose: per-note "in chat" switch and the catch-up state a background sweep
-- reads when the embedder or the vector store was down during a save.
--
-- Existing notes (D1): notes still waiting in the Inbox (status 'pending') arrive
-- OUT of chat, flagged for a one-time offer to use them all. Notes whose "Add to
-- memory" failed go INTO chat and the sweep embeds them.
--
-- Re-run safety: idempotent. After a first run no 'pending' or 'failed' row
-- exists unless an older Core image wrote one; a re-run applies the same rule.
--
-- Rollback: run the older Core image. It ignores the new columns, and the
-- narrower trigger only means fewer updated_at bumps. Its Inbox is empty (every
-- row is 'indexed'), and it shows the older Inbox notes (out of chat, no note
-- row) as "In memory" although chat cannot recall them; editing one answers 409
-- capture_note_missing. Dropping the columns is not needed.

ALTER TABLE captures ADD COLUMN IF NOT EXISTS in_chat BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE captures ADD COLUMN IF NOT EXISTS recall_state TEXT NOT NULL DEFAULT 'current';
ALTER TABLE captures ADD COLUMN IF NOT EXISTS recall_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE captures ADD COLUMN IF NOT EXISTS recall_next_at TIMESTAMPTZ;
ALTER TABLE captures ADD COLUMN IF NOT EXISTS recall_error TEXT;
ALTER TABLE captures ADD COLUMN IF NOT EXISTS older_note_offer BOOLEAN NOT NULL DEFAULT FALSE;

-- Only content changes move a note in "recently edited" order: recall bookkeeping,
-- the in-chat switch and the D1 move below must not re-stamp updated_at.
DROP TRIGGER IF EXISTS set_captures_updated_at ON captures;
CREATE TRIGGER set_captures_updated_at
  BEFORE UPDATE ON captures
  FOR EACH ROW
  WHEN (OLD.title IS DISTINCT FROM NEW.title OR OLD.text IS DISTINCT FROM NEW.text
        OR OLD.url IS DISTINCT FROM NEW.url OR OLD.tags IS DISTINCT FROM NEW.tags
        OR OLD.capture_type IS DISTINCT FROM NEW.capture_type)
  EXECUTE FUNCTION update_updated_at_column();

DO $$ BEGIN
  ALTER TABLE captures ADD CONSTRAINT captures_recall_state_chk
    CHECK (recall_state IN ('current', 'catching_up'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE INDEX IF NOT EXISTS captures_recall_due_idx
  ON captures (recall_next_at) WHERE recall_state = 'catching_up';

-- D1: notes waiting in the Inbox arrive out of chat, with the one-time offer.
UPDATE captures
   SET status = 'indexed', in_chat = FALSE, older_note_offer = TRUE,
       recall_state = 'current', indexed_at = COALESCE(indexed_at, now())
 WHERE status = 'pending';

-- D1: notes whose Add to memory failed go into chat (the member already asked).
UPDATE captures
   SET status = 'indexed', in_chat = TRUE, last_error = NULL,
       recall_state = 'catching_up', recall_next_at = now(),
       indexed_at = COALESCE(indexed_at, now())
 WHERE status = 'failed';
