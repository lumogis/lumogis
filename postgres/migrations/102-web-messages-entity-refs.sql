-- Migration 102: names of known entries in each saved answer (LUM-1037)
-- A list of {"entity_id", "text"} hints the answer's asker could see when it finished.
-- A hint, never a grant: every chat read keeps only the entries that reader can see.
-- Idempotent: safe to run twice.
ALTER TABLE web_messages ADD COLUMN IF NOT EXISTS entity_refs JSONB NULL;
-- Rollback: old Core images ignore the column, so `make rollback` needs no SQL.
-- By hand: ALTER TABLE web_messages DROP COLUMN entity_refs;
