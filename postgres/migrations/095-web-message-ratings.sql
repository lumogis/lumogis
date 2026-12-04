-- Migration 095: per-member ratings of chat answers (LUM-1047)
--
-- One row per (answer, member). A rating is changed in place and removed by deleting the
-- row. The FK cascade means deleting or purging a chat (or a branch) removes its ratings.
-- No hooks read this table: ratings never feed relevance learning or the graph (ADR 181's
-- feedback_log is deliberately not used). Idempotent.
--
-- Invariant (kept in code, not by the schema): user_id is the message owner's user_id. Every
-- writer selects the message with user_id = caller (set_message_rating) or keeps only the new
-- member's messages (the import filter). A future non-owner rater (LUM-594) must revisit
-- this comment and the admin count, which then counts non-owner ratings too.
--
-- Rollback: run an older Core image and leave the table in place (it never reads it, and the
-- FK cascade still works on deletes). DROP TABLE IF EXISTS web_message_ratings; deletes every
-- member's ratings and is only for removing the feature for good.

CREATE TABLE IF NOT EXISTS web_message_ratings (
    message_id  UUID        NOT NULL REFERENCES web_messages(message_id) ON DELETE CASCADE,
    user_id     TEXT        NOT NULL DEFAULT 'default',
    rating      SMALLINT    NOT NULL CHECK (rating IN (-1, 1)),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (message_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_web_message_ratings_user
    ON web_message_ratings (user_id);
