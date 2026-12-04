-- Migration 094: chat messages form a tree; pinned chats (LUM-1014)
--
-- parent_message_id beside seq (ADR 281): seq stays insert order and the uniqueness key; the
-- reading order of a chat is the path from its shown leaf (current_leaf_id) to a root.
-- Kept by triggers so every writer gets it — the chat route, the legacy POST /messages,
-- fork, per-user import, and an older Core image after `make rollback`.
-- Idempotent: every statement is safe to run twice.

ALTER TABLE web_messages
    ADD COLUMN IF NOT EXISTS parent_message_id UUID NULL;
-- A parent is always a row of the same chat: the FK is on (conversation_id, parent), so a
-- bad writer (or a partly colliding import) can never hang a row under another chat's — or
-- another member's — message, and a cascade never crosses chats.
CREATE UNIQUE INDEX IF NOT EXISTS web_messages_conversation_message_uniq
    ON web_messages (conversation_id, message_id);
DO $$ BEGIN
  ALTER TABLE web_messages ADD CONSTRAINT web_messages_parent_fk
    FOREIGN KEY (conversation_id, parent_message_id)
    REFERENCES web_messages (conversation_id, message_id) ON DELETE CASCADE;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE INDEX IF NOT EXISTS idx_web_messages_parent
    ON web_messages (conversation_id, parent_message_id);

ALTER TABLE web_conversations
    ADD COLUMN IF NOT EXISTS current_leaf_id UUID NULL,          -- no FK: readers fall back
    ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ NULL,
    ADD COLUMN IF NOT EXISTS summarised_through_seq INTEGER NOT NULL DEFAULT 0;

-- Backfill, only for chats not yet in the tree (current_leaf_id IS NULL), so a second run
-- never re-parents a root sibling made after the first one.
UPDATE web_messages m SET parent_message_id = p.prev
FROM (SELECT message_id,
             LAG(message_id) OVER (PARTITION BY conversation_id ORDER BY seq) AS prev
      FROM web_messages) p
WHERE m.message_id = p.message_id AND p.prev IS NOT NULL AND m.parent_message_id IS NULL
  AND m.conversation_id IN (SELECT conversation_id FROM web_conversations
                            WHERE current_leaf_id IS NULL);

UPDATE web_conversations c SET current_leaf_id = x.message_id
FROM (SELECT DISTINCT ON (conversation_id) conversation_id, message_id
      FROM web_messages ORDER BY conversation_id, seq DESC) x
WHERE c.conversation_id = x.conversation_id AND c.current_leaf_id IS NULL;

-- "Summarised up to" by seq: the seq of the N-th row, N = summarised_message_count.
UPDATE web_conversations c SET summarised_through_seq = x.seq
FROM (SELECT conversation_id, seq,
             ROW_NUMBER() OVER (PARTITION BY conversation_id ORDER BY seq) AS rn
      FROM web_messages) x
WHERE c.conversation_id = x.conversation_id AND x.rn = c.summarised_message_count
  AND c.summarised_through_seq = 0 AND c.summarised_message_count > 0;

CREATE INDEX IF NOT EXISTS idx_web_conversations_user_pinned
    ON web_conversations (user_id, pinned_at DESC) WHERE pinned_at IS NOT NULL;

-- A writer that names no parent and no seq (begin_turn, the legacy route, an older Core)
-- appends to the shown branch. A writer that numbers its rows (import) names their parents,
-- so a NULL parent there is a root. Named so it sorts before web_messages_seq.
-- Writers that rely on this default insert one row per statement (AFTER ROW triggers move
-- the leaf only at statement end).
CREATE OR REPLACE FUNCTION web_messages_assign_parent() RETURNS TRIGGER AS $$
DECLARE leaf UUID;
BEGIN
    IF NEW.parent_message_id IS NULL AND NEW.seq IS NULL THEN
        SELECT current_leaf_id INTO leaf FROM web_conversations
          WHERE conversation_id = NEW.conversation_id FOR UPDATE;
        IF leaf IS NOT NULL AND NOT EXISTS (
             SELECT 1 FROM web_messages
             WHERE message_id = leaf AND conversation_id = NEW.conversation_id) THEN
            SELECT message_id INTO leaf FROM web_messages
              WHERE conversation_id = NEW.conversation_id ORDER BY seq DESC LIMIT 1;
        END IF;
        NEW.parent_message_id := leaf;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER web_messages_parent BEFORE INSERT ON web_messages
    FOR EACH ROW EXECUTE FUNCTION web_messages_assign_parent();

-- Insert bookkeeping (086) + the shown leaf follows an append to it.
CREATE OR REPLACE FUNCTION web_messages_bump_count() RETURNS TRIGGER AS $$
BEGIN
    -- The message's own time, not NOW(): an import replays old rows and must
    -- not make every imported chat look active today.
    UPDATE web_conversations
       SET message_count = message_count + 1,
           last_message_at = GREATEST(COALESCE(last_message_at, NEW.created_at), NEW.created_at),
           current_leaf_id = CASE
               WHEN current_leaf_id IS NULL
                 OR current_leaf_id IS NOT DISTINCT FROM NEW.parent_message_id
               THEN NEW.message_id ELSE current_leaf_id END,
           updated_at = NOW()
     WHERE conversation_id = NEW.conversation_id;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Delete bookkeeping (086) + repair a deleted leaf + keep "summarised through" below the
-- highest remaining seq (seq values are reused after a trailing delete).
CREATE OR REPLACE FUNCTION web_messages_drop_count() RETURNS TRIGGER AS $$
BEGIN
    UPDATE web_conversations
       SET message_count = GREATEST(message_count - 1, 0),
           summarised_message_count = LEAST(summarised_message_count,
                                            GREATEST(message_count - 1, 0)),
           summarised_through_seq = LEAST(summarised_through_seq,
               COALESCE((SELECT MAX(seq) FROM web_messages
                         WHERE conversation_id = OLD.conversation_id), 0)),
           current_leaf_id = CASE WHEN current_leaf_id = OLD.message_id
               THEN (SELECT message_id FROM web_messages
                     WHERE conversation_id = OLD.conversation_id
                     ORDER BY seq DESC LIMIT 1)
               ELSE current_leaf_id END
     WHERE conversation_id = OLD.conversation_id;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql;
-- (web_messages_count and web_messages_drop_count triggers already exist from 027/086 and
-- call these functions by name; no CREATE TRIGGER needed for them.)

-- ── Rollback ──────────────────────────────────────────────────────────────────
-- Old Core images ignore the new columns, and the triggers keep their rows in the tree
-- (each append becomes a child of the shown leaf). An older Core's replace deletes every
-- row with seq >= the target, which also removes later versions on other branches; that
-- is the pre-LUM-1014 behaviour. An older Core also READS every row by seq: a chat with
-- more than one version shows all versions interleaved, and its next summary reads them
-- all. Chats without versions read as before. Rolling forward again restores the view.
-- By hand:
--   DROP TRIGGER web_messages_parent ON web_messages; DROP FUNCTION web_messages_assign_parent();
--   restore the 086 bodies of web_messages_bump_count() and web_messages_drop_count();
--   DROP INDEX idx_web_messages_parent, idx_web_conversations_user_pinned;
--   (after dropping the FK) DROP INDEX web_messages_conversation_message_uniq;
--   ALTER TABLE web_messages DROP CONSTRAINT web_messages_parent_fk, DROP COLUMN parent_message_id;
--   ALTER TABLE web_conversations DROP COLUMN current_leaf_id, DROP COLUMN pinned_at,
--       DROP COLUMN summarised_through_seq;
