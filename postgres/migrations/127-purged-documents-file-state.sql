-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 127: the state of a deleted document's file.
-- A file that still lies in the inbox with this time and size is not read in again.

BEGIN;

ALTER TABLE purged_documents
    ADD COLUMN IF NOT EXISTS source_mtime_ns BIGINT,
    ADD COLUMN IF NOT EXISTS source_size     BIGINT;

COMMIT;

-- Rollback (manual; the project's migrations are apply-only):
-- ALTER TABLE purged_documents DROP COLUMN source_size, DROP COLUMN source_mtime_ns;
