-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 142: where entries stand on a member's map. user_id is the VIEWER,
-- entity_id the row that viewer sees. No name, no date. user_id has no default on
-- purpose: every writer names it. The index serves the cascade from entities.

BEGIN;

CREATE TABLE IF NOT EXISTS entity_map_places (
    user_id   TEXT    NOT NULL,
    entity_id UUID    NOT NULL REFERENCES entities(entity_id) ON DELETE CASCADE,
    x         INTEGER NOT NULL,
    y         INTEGER NOT NULL,
    PRIMARY KEY (user_id, entity_id)
);
CREATE INDEX IF NOT EXISTS entity_map_places_entity_idx ON entity_map_places (entity_id);

COMMIT;

-- Rollback (manual; the project's migrations are apply-only):
-- DROP TABLE entity_map_places;
