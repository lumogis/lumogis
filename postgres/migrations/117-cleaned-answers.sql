-- Migration 117: what went online as cleaned text, and the member's health choice (LUM-1126).
-- web_messages.cleaned, on an answer only: the exact text that was sent and the list of labels
-- with the values behind them. It lives on the answer's row, so it is deleted with the chat or
-- the member, copied by a fork and carried by the member's export.
ALTER TABLE web_messages ADD COLUMN IF NOT EXISTS cleaned JSONB NULL;
-- Follow-up questions look up a member's latest cleaned answers.
CREATE INDEX IF NOT EXISTS idx_web_messages_cleaned
    ON web_messages (user_id, created_at DESC) WHERE cleaned IS NOT NULL;
-- May health text go online as cleaned text? Off unless the member turns it on.
ALTER TABLE privacy_user_settings
    ADD COLUMN IF NOT EXISTS health_online BOOLEAN NOT NULL DEFAULT FALSE;
-- Rollback (the record of what was sent is lost; the answers stay):
--   ALTER TABLE web_messages DROP COLUMN IF EXISTS cleaned;
--   ALTER TABLE privacy_user_settings DROP COLUMN IF EXISTS health_online;
--   DELETE FROM schema_migrations WHERE filename = '117-cleaned-answers.sql';
