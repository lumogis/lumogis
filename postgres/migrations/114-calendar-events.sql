-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- LUM-1132: what a calendar signal is about, beside its `signals` row.
--
-- `signals` has no place for an event's end, place or description, and a poll must
-- be able to tell a changed event from an unchanged one (`fingerprint`) and ask the
-- calendar about one that is no longer listed (`object_url`). One row per occurrence
-- of a repeating event. Times are UTC; `ends_at` is exclusive.
--
-- NO explicit BEGIN/COMMIT: db_migrations.py runs each file in one transaction.
--
-- Rollback (manual): DROP TABLE IF EXISTS calendar_events;

CREATE TABLE IF NOT EXISTS calendar_events (
    signal_id   UUID PRIMARY KEY REFERENCES signals(signal_id) ON DELETE CASCADE,
    user_id     TEXT NOT NULL,
    uid         TEXT NOT NULL,
    occurrence  TEXT NOT NULL DEFAULT '',
    starts_at   TIMESTAMPTZ NOT NULL,
    ends_at     TIMESTAMPTZ NOT NULL,
    all_day     BOOLEAN NOT NULL DEFAULT FALSE,
    location    TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    object_url  TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_calendar_events_window ON calendar_events (user_id, ends_at);
