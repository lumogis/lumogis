-- SPDX-License-Identifier: AGPL-3.0-only
-- LUM-1222: facts a member confirms, the marks that keep deleted ones from coming back,
-- and what they need elsewhere. Idempotent; the runner applies each file in one transaction.
-- Rollback: DROP TABLE facts, fact_marks; then drop web_messages.fact_refs and .seeded and
-- member_instructions.use_facts and .notice_facts. Older images ignore them.

CREATE TABLE IF NOT EXISTS facts (
    id                     UUID PRIMARY KEY,
    user_id                TEXT NOT NULL,
    scope                  TEXT NOT NULL DEFAULT 'personal' CHECK (scope IN ('personal', 'shared')),
    state                  TEXT NOT NULL CHECK (state IN ('offered', 'kept')),
    -- The sentence the person said, wrote or said yes to. Always there.
    text                   TEXT NOT NULL CHECK (char_length(text) BETWEEN 1 AND 300),
    -- Filled by later tickets (LUM-1195: family, places, events), all empty until then.
    subject                TEXT NULL,
    subject_entity_id      UUID NULL,
    relation               TEXT NULL,
    target                 TEXT NULL,
    target_entity_id       UUID NULL,
    start_on               DATE NULL,
    start_precision        TEXT NULL CHECK (start_precision IN ('day', 'month', 'year')),
    end_on                 DATE NULL,
    end_precision          TEXT NULL CHECK (end_precision IN ('day', 'month', 'year')),
    source                 TEXT NOT NULL CHECK (source IN ('told', 'noticed', 'typed')),
    source_conversation_id UUID NULL,
    said_at                TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    kept_at                TIMESTAMPTZ NULL,   -- the person's yes
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT facts_yes CHECK ((state = 'kept') = (kept_at IS NOT NULL)),
    CONSTRAINT facts_offer_private CHECK (state = 'kept' OR scope = 'personal'),
    CONSTRAINT facts_dates CHECK ((start_on IS NULL) = (start_precision IS NULL)
                              AND (end_on IS NULL) = (end_precision IS NULL))
);
CREATE INDEX IF NOT EXISTS facts_user_idx ON facts (user_id, state);
CREATE INDEX IF NOT EXISTS facts_shared_idx ON facts (scope) WHERE scope = 'shared';
CREATE INDEX IF NOT EXISTS facts_chat_idx ON facts (source_conversation_id) WHERE state = 'offered';

-- What must not come back: hashed words of a deleted, corrected or refused fact, never its text.
CREATE TABLE IF NOT EXISTS fact_marks (
    id         UUID PRIMARY KEY,
    user_id    TEXT NOT NULL,
    salt       TEXT NOT NULL,
    words      TEXT[] NOT NULL,              -- hashes of the fact's words
    must       TEXT[] NOT NULL DEFAULT '{}', -- of these, the ones a correction took out
    recall     BOOLEAN NOT NULL,             -- also leave it out of recalled chat summaries
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS fact_marks_user_idx ON fact_marks (user_id);

ALTER TABLE web_messages ADD COLUMN IF NOT EXISTS fact_refs JSONB NULL; -- ids of facts an answer used
-- A row copied in when a chat is continued: maybe another member's words or a model's summary.
-- Older rows count as copied, because nobody can tell them apart: noticing starts with new messages.
ALTER TABLE web_messages ADD COLUMN IF NOT EXISTS seeded BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE web_messages ALTER COLUMN seeded SET DEFAULT FALSE;

-- The two switches live with "About you". Added only when missing, so a second run never
-- overwrites a choice; use_facts starts as the member's "use these in my chats" today.
DO $$
BEGIN
    IF to_regclass('member_instructions') IS NULL THEN
        RETURN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = current_schema()
                     AND table_name = 'member_instructions' AND column_name = 'use_facts') THEN
        ALTER TABLE member_instructions ADD COLUMN use_facts BOOLEAN NOT NULL DEFAULT TRUE;
        UPDATE member_instructions SET use_facts = enabled;
    END IF;
    ALTER TABLE member_instructions
        ADD COLUMN IF NOT EXISTS notice_facts BOOLEAN NOT NULL DEFAULT TRUE;
END
$$;
