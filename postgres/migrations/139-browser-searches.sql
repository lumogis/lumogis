-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 139: price searches a chat asked of the member's browser (LUM-1211).
-- The browser takes a row, runs the search and sends the offers back. Offers are never
-- stored here, only in the answer. The table takes no address: keep it so.

BEGIN;

CREATE TABLE IF NOT EXISTS browser_searches (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         TEXT        NOT NULL,
    -- The answer the result is written into. Deleting the chat deletes the search.
    message_id      UUID        NOT NULL REFERENCES web_messages(message_id) ON DELETE CASCADE,
    conversation_id UUID        NOT NULL,
    site            TEXT        NOT NULL CHECK (site IN ('facebook', 'ebay', 'gumtree')),
    words           TEXT        NOT NULL CHECK (char_length(words) BETWEEN 1 AND 80),
    max_price       NUMERIC(12,2) NULL CHECK (max_price > 0),
    state           TEXT        NOT NULL DEFAULT 'waiting'
                    CHECK (state IN ('waiting', 'running', 'finished')),
    stop_wanted     BOOLEAN     NOT NULL DEFAULT FALSE,
    done            SMALLINT    NOT NULL DEFAULT 0,
    total           SMALLINT    NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    alive_at        TIMESTAMPTZ NULL,   -- last sign of life of the browser
    finished_at     TIMESTAMPTZ NULL
);

-- One search at a time for each member.
CREATE UNIQUE INDEX IF NOT EXISTS browser_searches_one_active
    ON browser_searches (user_id) WHERE state <> 'finished';
CREATE INDEX IF NOT EXISTS browser_searches_message_idx ON browser_searches (message_id);

COMMIT;

-- Rollback (manual; the project's migrations are apply-only):
-- DROP TABLE browser_searches;
