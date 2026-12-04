-- Migration 090: which ingest pipeline read each document (LUM-972)
-- 1 = before LUM-972 (flat chunks, no pages), or a later read that skipped OCR pages
--     (page cap, time budget or a failed page), so the next Rescan tries again.
-- 2 = structure-aware chunks with pages, read completely.
-- An admin Rescan re-reads rows below the current version; the start-up scan does not.
-- Idempotent: safe to run twice.
ALTER TABLE file_index ADD COLUMN IF NOT EXISTS ingest_version SMALLINT NOT NULL DEFAULT 1;
-- Rollback: older Core images ignore the column, so `make rollback` needs no SQL.
-- By hand: ALTER TABLE file_index DROP COLUMN ingest_version;
