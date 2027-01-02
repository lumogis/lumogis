-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 137: where a source's address was when it was saved: TRUE at home, FALSE on
-- the internet, NULL not known yet (an older row: the next successful check writes it),
-- or not used (mail, Paperless, calendar logins).

ALTER TABLE sources ADD COLUMN IF NOT EXISTS at_home BOOLEAN;

-- Rollback (manual; the project's migrations are apply-only):
-- ALTER TABLE sources DROP COLUMN at_home;
