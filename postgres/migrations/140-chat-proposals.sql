-- SPDX-License-Identifier: AGPL-3.0-only
--
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 140: the card of a prepared reminder, list or note, saved beside its answer
-- (LUM-1212). It goes with the message: deleting the chat or the member deletes it.
ALTER TABLE web_messages ADD COLUMN IF NOT EXISTS proposal JSONB NULL;
