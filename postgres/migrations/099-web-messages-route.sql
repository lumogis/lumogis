-- Migration 099: where each saved answer was made (LUM-878)
--
-- The chat router records, on each answer it routes, the path (on this computer or
-- online), whether the member chose Auto, whether a piece that Auto keeps on this
-- computer went online raw, and whether the turn held such a piece at all (a tool
-- result found during the answer included). The last flag is how a later turn's
-- history keeps its earlier turns' labels. 'cleaned' is allowed now so a later
-- cleaned online path needs no constraint change. No text, paths or ids.
-- Idempotent: safe to run twice.

ALTER TABLE web_messages
  ADD COLUMN IF NOT EXISTS route_path TEXT NULL
    CHECK (route_path IS NULL OR route_path IN ('local', 'cloud', 'cleaned')),
  ADD COLUMN IF NOT EXISTS route_auto BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS route_kept_local_sent BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS route_kept_local_seen BOOLEAN NOT NULL DEFAULT FALSE;

-- Rollback: old Core images ignore the columns, so `make rollback` needs no SQL.
-- By hand: ALTER TABLE web_messages DROP COLUMN route_path, DROP COLUMN route_auto,
--   DROP COLUMN route_kept_local_sent, DROP COLUMN route_kept_local_seen;
