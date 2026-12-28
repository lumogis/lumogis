-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 124: finishing a partial document purge.
-- Household search points of entries that still have to go, and how often the sweep tried.

BEGIN;

ALTER TABLE purged_documents
    ADD COLUMN IF NOT EXISTS shared_entity_ids JSONB NOT NULL DEFAULT '[]',
    ADD COLUMN IF NOT EXISTS sweep_attempts    INT   NOT NULL DEFAULT 0;

COMMIT;

-- Rollback (manual; the project's migrations are apply-only):
-- ALTER TABLE purged_documents DROP COLUMN sweep_attempts, DROP COLUMN shared_entity_ids;
