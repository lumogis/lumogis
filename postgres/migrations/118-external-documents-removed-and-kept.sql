-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- LUM-733: set when the Paperless check removed a document, so that it can be taken in
-- again when Paperless lists it again (restored from its trash). It stays NULL for a
-- document the member deleted in Lumogis, which must never come back that way.
--
-- Additive and nullable; an older Core ignores it.
-- Rollback (manual): ALTER TABLE external_documents DROP COLUMN removed_upstream_at;
ALTER TABLE external_documents
    ADD COLUMN IF NOT EXISTS removed_upstream_at TIMESTAMPTZ;

COMMENT ON COLUMN external_documents.removed_upstream_at IS
    'LUM-733: when the Paperless check removed this document. Cleared when it comes back.';

-- A document reported as kept (too many gone at once without trash evidence). It is not
-- removed on absence again and no longer counts against later, single removals. Cleared
-- when Paperless lists it again.
ALTER TABLE external_documents
    ADD COLUMN IF NOT EXISTS held_at TIMESTAMPTZ;

COMMENT ON COLUMN external_documents.held_at IS
    'LUM-733: when the Paperless check reported this document as kept.';
