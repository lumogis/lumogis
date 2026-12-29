-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- An archived chat is off the chat list and nothing else: NULL = in the list.
-- Additive and idempotent; an older Core ignores the column.

ALTER TABLE web_conversations ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ NULL;
