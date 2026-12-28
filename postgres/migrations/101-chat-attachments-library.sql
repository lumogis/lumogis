-- Migration 101: a Library document attached to a chat by id (LUM-1030).
-- A 'library' row holds the file_index id the member picked and nothing else: no file
-- (so no hook can unlink a Library file, and the Data check is unchanged) and no text
-- (it is read live each turn within what the reader can see). Idempotent.
ALTER TABLE chat_attachments
    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'upload';
ALTER TABLE chat_attachments
    ADD COLUMN IF NOT EXISTS document_id BIGINT NULL;   -- file_index.id; no FK (see the ADR)
ALTER TABLE chat_attachments DROP CONSTRAINT IF EXISTS chat_attachments_size_bytes_check;
ALTER TABLE chat_attachments DROP CONSTRAINT IF EXISTS chat_attachments_source_check;
ALTER TABLE chat_attachments ADD CONSTRAINT chat_attachments_source_check
    CHECK (source IN ('upload', 'library'));
ALTER TABLE chat_attachments DROP CONSTRAINT IF EXISTS chat_attachments_source_shape;
ALTER TABLE chat_attachments ADD CONSTRAINT chat_attachments_source_shape CHECK (
    (source = 'upload' AND document_id IS NULL AND size_bytes > 0)
    OR (source = 'library' AND document_id IS NOT NULL AND document_id > 0
        AND stored_path IS NULL AND filed_at IS NULL AND text IS NULL
        AND ingest_job_id IS NULL AND size_bytes = 0 AND status = 'ready')
);
CREATE INDEX IF NOT EXISTS idx_chat_attachments_document
    ON chat_attachments (user_id, document_id) WHERE document_id IS NOT NULL;

-- Rollback: old Core images ignore both columns (an old image shows a Library row as a
-- chip that was not filed and never reads it); `make rollback` needs no SQL. By hand:
--   DELETE FROM chat_attachments WHERE source = 'library';
--   ALTER TABLE chat_attachments DROP CONSTRAINT IF EXISTS chat_attachments_source_shape;
--   ALTER TABLE chat_attachments DROP CONSTRAINT IF EXISTS chat_attachments_source_check;
--   ALTER TABLE chat_attachments ADD CONSTRAINT chat_attachments_size_bytes_check CHECK (size_bytes > 0);
--   DROP INDEX IF EXISTS idx_chat_attachments_document;
--   ALTER TABLE chat_attachments DROP COLUMN document_id, DROP COLUMN source;
