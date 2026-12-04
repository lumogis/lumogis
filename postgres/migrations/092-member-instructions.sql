-- Migration 092: personal instructions used in every chat (LUM-1018).
-- One row per member; no FK to users (AUTH_ENABLED=false runs with an empty users
-- table and the synthetic 'default' user). Deleted explicitly by delete_user.
-- Idempotent. Old Core images ignore the table.
-- Rollback: DROP TABLE IF EXISTS member_instructions;  (loses the instructions only;
-- nothing references the table).
CREATE TABLE IF NOT EXISTS member_instructions (
    user_id      TEXT PRIMARY KEY,
    about_you    TEXT NOT NULL DEFAULT '',
    answer_style TEXT NOT NULL DEFAULT '',
    enabled      BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT member_instructions_length CHECK (
        char_length(about_you) <= 1000 AND char_length(answer_style) <= 1000
    )
);
