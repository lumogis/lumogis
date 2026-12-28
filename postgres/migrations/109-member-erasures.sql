-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 109: account erasures in progress and done (LUM-188).
--
-- Deleting a member removes their rows in one transaction, and the same transaction
-- writes one row here. The search index, the knowledge graph and the files are separate
-- stores that can be down at that moment, so this row is what the background sweep
-- (services/user_erasure.py) retries from. It holds an opaque id and counts only: no
-- email, no name and no content.
--
-- The column is ``erased_user_id``, not ``user_id``, on purpose: the row must outlive the
-- member's data, and every table with a ``user_id`` column is erased.

CREATE TABLE IF NOT EXISTS member_erasures (
    id               UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    erased_user_id   TEXT        NOT NULL UNIQUE,
    self_requested   BOOLEAN     NOT NULL,
    receipt          JSONB       NOT NULL DEFAULT '{}'::jsonb,
    -- Storage keys of email attachments staged for sending: these files are not in a
    -- folder named after the member. Emptied once the files are gone.
    staged_files     JSONB       NOT NULL DEFAULT '[]'::jsonb,
    -- [collection, old source id, new source id] for each shared item that stays, until
    -- its vectors name the new id.
    kept_items       JSONB       NOT NULL DEFAULT '[]'::jsonb,
    graph_erased_at  TIMESTAMPTZ NULL,      -- NULL while the graph was never reachable
    attempts         INTEGER     NOT NULL DEFAULT 0,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at     TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS member_erasures_open_idx
    ON member_erasures (next_attempt_at) WHERE completed_at IS NULL;
