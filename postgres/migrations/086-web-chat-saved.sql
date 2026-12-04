-- Migration 086: chats saved on the server (LUM-994)
--
-- Makes web_messages ordered (seq, assigned by a trigger so every writer gets it)
-- and gives web_conversations the bookkeeping the chat list and the summary
-- trigger need. Idempotent: every statement is safe to run twice.

ALTER TABLE web_messages
    ADD COLUMN IF NOT EXISTS seq INTEGER,
    ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'complete';

DO $$ BEGIN
  ALTER TABLE web_messages ADD CONSTRAINT web_messages_status_check
    CHECK (status IN ('complete', 'streaming', 'stopped', 'error'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

ALTER TABLE web_conversations
    ADD COLUMN IF NOT EXISTS last_message_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS summarised_message_count INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS title_set_by_user BOOLEAN NOT NULL DEFAULT FALSE;

-- Backfill order from the old timestamp order (ties broken by id).
UPDATE web_messages m SET seq = o.rn
FROM (SELECT message_id,
             ROW_NUMBER() OVER (PARTITION BY conversation_id
                                ORDER BY created_at, message_id) AS rn
      FROM web_messages) o
WHERE m.message_id = o.message_id AND m.seq IS NULL;

UPDATE web_conversations c SET last_message_at = x.mx
FROM (SELECT conversation_id, MAX(created_at) AS mx FROM web_messages GROUP BY conversation_id) x
WHERE c.conversation_id = x.conversation_id AND c.last_message_at IS NULL;

-- No catch-up: every chat from before this release counts as summarised up to
-- its current length, with or without a summary. Old chats enter memory only
-- if the member continues them (LUM-994 arbitration R1, finding 5.2).
UPDATE web_conversations c SET summarised_message_count = c.message_count
WHERE c.summarised_message_count = 0;

ALTER TABLE web_messages ALTER COLUMN seq SET NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS web_messages_conversation_seq_uniq
    ON web_messages (conversation_id, seq);

CREATE INDEX IF NOT EXISTS idx_web_conversations_user_last_message
    ON web_conversations (user_id, last_message_at DESC, conversation_id DESC)
    WHERE message_count > 0;
CREATE INDEX IF NOT EXISTS idx_web_conversations_unsummarised
    ON web_conversations (last_message_at)
    WHERE message_count > summarised_message_count;

-- Summary-job lookups by chat id (queue_chat_summary, the sweep's NOT EXISTS,
-- cancel_pending_session_end_jobs). done/dead rows are never pruned, so the
-- lookup must not scan them all (LUM-994 arbitration R2, finding 1.5).
CREATE INDEX IF NOT EXISTS idx_user_batch_jobs_summary_session
    ON user_batch_jobs ((payload->>'session_id'), kind, status)
    WHERE kind IN ('session_end', 'chat_summary');

-- Order is assigned here so every writer (chat route, legacy POST /messages,
-- upload, per-user import) gets it. The row lock serialises concurrent turns.
CREATE OR REPLACE FUNCTION web_messages_assign_seq() RETURNS TRIGGER AS $$
BEGIN
    IF NEW.seq IS NULL THEN
        PERFORM 1 FROM web_conversations
          WHERE conversation_id = NEW.conversation_id FOR UPDATE;
        SELECT COALESCE(MAX(seq), 0) + 1 INTO NEW.seq
          FROM web_messages WHERE conversation_id = NEW.conversation_id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER web_messages_seq BEFORE INSERT ON web_messages
    FOR EACH ROW EXECUTE FUNCTION web_messages_assign_seq();

CREATE OR REPLACE FUNCTION web_messages_bump_count() RETURNS TRIGGER AS $$
BEGIN
    -- The message's own time, not NOW(): an import replays old rows and must
    -- not make every imported chat look active today.
    UPDATE web_conversations
       SET message_count = message_count + 1,
           last_message_at = GREATEST(COALESCE(last_message_at, NEW.created_at), NEW.created_at),
           updated_at = NOW()
     WHERE conversation_id = NEW.conversation_id;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Keep the counts true if a single message is ever deleted (LUM-1015 cut).
-- A whole-chat purge deletes the messages and then the conversation; the
-- UPDATE here is harmless there.
CREATE OR REPLACE FUNCTION web_messages_drop_count() RETURNS TRIGGER AS $$
BEGIN
    UPDATE web_conversations
       SET message_count = GREATEST(message_count - 1, 0),
           summarised_message_count = LEAST(summarised_message_count,
                                            GREATEST(message_count - 1, 0))
     WHERE conversation_id = OLD.conversation_id;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER web_messages_drop_count AFTER DELETE ON web_messages
    FOR EACH ROW EXECUTE FUNCTION web_messages_drop_count();

-- ── Rollback (the repo has no down migrations; kept here as a comment) ───────
-- Old Core images ignore the new columns, so `make rollback` to the previous
-- image works without this SQL. To undo the schema by hand:
--   DROP TRIGGER web_messages_seq ON web_messages;
--   DROP FUNCTION web_messages_assign_seq();
--   DROP TRIGGER web_messages_drop_count ON web_messages;
--   DROP FUNCTION web_messages_drop_count();
--   DROP INDEX web_messages_conversation_seq_uniq, idx_web_conversations_user_last_message,
--              idx_web_conversations_unsummarised, idx_user_batch_jobs_summary_session;
--   ALTER TABLE web_messages DROP COLUMN seq, DROP COLUMN status;
--   ALTER TABLE web_conversations DROP COLUMN last_message_at,
--       DROP COLUMN summarised_message_count, DROP COLUMN title_set_by_user;
--   -- and restore the migration-027 body of web_messages_bump_count():
--   --   UPDATE web_conversations SET message_count = message_count + 1, updated_at = NOW()
--   --   WHERE conversation_id = NEW.conversation_id;
