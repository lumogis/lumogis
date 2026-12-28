-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- LUM-733: when Paperless first answered "no such document" without the document being in
-- its trash. Such a document is removed only when it is still missing a day later, so the
-- first sighting has to survive between checks. NULL means it was there at the last check,
-- or was never found missing.
--
-- Additive and nullable; an older Core ignores it.
-- Rollback (manual): ALTER TABLE external_documents DROP COLUMN missing_since;
ALTER TABLE external_documents
    ADD COLUMN IF NOT EXISTS missing_since TIMESTAMPTZ;

COMMENT ON COLUMN external_documents.missing_since IS
    'LUM-733: first check that found this document gone upstream without trash evidence. '
    'Cleared when a later check finds it again.';
