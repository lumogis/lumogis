-- Migration 091: files and photos attached in a chat (LUM-1017)
-- Personal only: no scope column; attachments are never shared (a shared chat shares its
-- summary, never its files). Idempotent. Old Core images ignore the table.
CREATE TABLE IF NOT EXISTS chat_attachments (
    id                   UUID PRIMARY KEY,
    user_id              TEXT NOT NULL DEFAULT 'default',
    conversation_id      UUID NULL REFERENCES web_conversations(conversation_id) ON DELETE CASCADE,
    message_id           UUID NULL REFERENCES web_messages(message_id) ON DELETE SET NULL,
    stored_path          TEXT NULL,            -- NULL once removed from Library
    original_filename    TEXT NOT NULL,        -- as uploaded, <= 512 chars
    stored_suffix        TEXT NOT NULL,        -- canonical, e.g. '.jpg', '.pdf'
    mime_type            TEXT NOT NULL,        -- from the sniff (images) or the suffix
    kind                 TEXT NOT NULL CHECK (kind IN ('image', 'document')),
    size_bytes           BIGINT NOT NULL CHECK (size_bytes > 0),
    status               TEXT NOT NULL DEFAULT 'reading'
                         CHECK (status IN ('reading', 'ready', 'failed')),
    error                TEXT NULL CHECK (error IS NULL OR error IN
                         ('extract_failed', 'interrupted', 'storage_missing')),
    text                 TEXT NULL,            -- capped at 200 000 chars
    text_truncated       BOOLEAN NOT NULL DEFAULT FALSE,
    read_attempt         INT NOT NULL DEFAULT 1,  -- +1 on every retry; a read writes only its own attempt
    read_started_at      TIMESTAMPTZ NULL,     -- set when the worker starts this attempt (NULL = queued)
    ocr_used             BOOLEAN NOT NULL DEFAULT FALSE,
    ocr_pages_skipped    INT NOT NULL DEFAULT 0,
    ingest_job_id        BIGINT NULL,          -- user_batch_jobs.id (no FK: jobs are pruned)
    filed_at             TIMESTAMPTZ NULL,     -- set when the Library job was enqueued
    removed_from_library BOOLEAN NOT NULL DEFAULT FALSE,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chat_attachments_bound_has_chat
        CHECK (message_id IS NULL OR conversation_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_chat_attachments_conversation
    ON chat_attachments (user_id, conversation_id, created_at DESC)
    WHERE conversation_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_chat_attachments_unsent
    ON chat_attachments (created_at) WHERE conversation_id IS NULL;
-- The FK's ON DELETE SET NULL and the read model both look rows up by message.
CREATE INDEX IF NOT EXISTS idx_chat_attachments_message
    ON chat_attachments (message_id) WHERE message_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_chat_attachments_stored_path
    ON chat_attachments (user_id, stored_path) WHERE stored_path IS NOT NULL;
-- update_updated_at_column() is defined in 003, as 009 and 020 use it.
CREATE OR REPLACE TRIGGER chat_attachments_updated_at BEFORE UPDATE ON chat_attachments
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- Rollback: old Core images ignore the table; `make rollback` needs no SQL.
-- By hand: DROP TABLE chat_attachments;  (stored files stay under uploads/<user_id>/,
-- and the ones that were sent are Library documents)
