-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 130: reminders (LUM-1143). One row per reminder, private to its member.
-- The 30 second sweep reads only this table.

BEGIN;

CREATE TABLE IF NOT EXISTS reminders (
    id            UUID PRIMARY KEY,
    user_id       TEXT        NOT NULL,
    text          TEXT        NOT NULL CHECK (char_length(text) BETWEEN 1 AND 500),
    -- Bounded, so that a hand-edited archive can't stop the sweep with a date out of range.
    start_date    DATE        NOT NULL CHECK (start_date BETWEEN '1970-01-01' AND '2999-12-31'),
    at_time       TIME        NOT NULL,
    timezone      TEXT        NOT NULL,
    repeat        TEXT        NOT NULL DEFAULT 'none'
                  CHECK (repeat IN ('none', 'day', 'week', 'month', 'year')),
    every         SMALLINT    NOT NULL DEFAULT 1 CHECK (every BETWEEN 1 AND 52),
    weekdays      TEXT        NOT NULL DEFAULT ''
                  CHECK (weekdays ~ '^((mon|tue|wed|thu|fri|sat|sun)(,(mon|tue|wed|thu|fri|sat|sun)){0,6})?$'),
    paused        BOOLEAN     NOT NULL DEFAULT FALSE,
    next_at       TIMESTAMPTZ NULL,   -- the next ring of the schedule
    due_at        TIMESTAMPTZ NULL,   -- the time that came and is not done yet
    snoozed_until TIMESTAMPTZ NULL,   -- rings again then; only with due_at
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS reminders_user_idx ON reminders (user_id);
CREATE INDEX IF NOT EXISTS reminders_next_idx ON reminders (next_at) WHERE next_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS reminders_snooze_idx
    ON reminders (snoozed_until) WHERE snoozed_until IS NOT NULL;

COMMIT;

-- Rollback (manual; the project's migrations are apply-only):
-- DROP TABLE reminders;
