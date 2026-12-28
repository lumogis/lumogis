-- LUM-907: Home Assistant speakers. Six household tables for the speaker credential, the speakers
-- Core has seen, the 10-minute copy of a voice conversation, and the hand-off / approval requests.
-- Only speaker_member_prefs is member data (export, remap, delete). Idempotent; the runner wraps it
-- in a transaction.

CREATE TABLE IF NOT EXISTS speaker_tokens (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    token_prefix  TEXT NOT NULL CHECK (char_length(token_prefix) = 16),
    token_hash    TEXT NOT NULL CHECK (char_length(token_hash) = 64),
    label         TEXT NOT NULL CHECK (char_length(label) BETWEEN 1 AND 60),
    created_by    TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at  TIMESTAMPTZ,
    revoked_at    TIMESTAMPTZ,
    revoked_by    TEXT
);
CREATE INDEX IF NOT EXISTS speaker_tokens_active_prefix
    ON speaker_tokens (token_prefix) WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS house_speakers (
    satellite_id        TEXT PRIMARY KEY CHECK (satellite_id ~ '^[a-z0-9_]+\.[a-z0-9_]+$'),
    area_id             TEXT CHECK (area_id IS NULL OR char_length(area_id) <= 64),
    label               TEXT NOT NULL DEFAULT '' CHECK (char_length(label) <= 40),
    member_ids          TEXT[] NOT NULL DEFAULT '{}',
    personal_read_aloud BOOLEAN NOT NULL DEFAULT false,
    first_seen          TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS speaker_member_prefs (
    user_id              TEXT PRIMARY KEY DEFAULT 'default',
    handoffs             BOOLEAN NOT NULL DEFAULT true,
    unaddressed          BOOLEAN NOT NULL DEFAULT false,
    read_aloud_sensitive BOOLEAN NOT NULL DEFAULT false,
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS speaker_conversations (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ha_conversation_id TEXT NOT NULL UNIQUE CHECK (char_length(ha_conversation_id) <= 64),
    satellite_id       TEXT,
    device_id          TEXT,
    area_id            TEXT,
    -- Messages up to this seq were handed to a phone already; the next question starts after them.
    handed_off_seq     INTEGER NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_turn_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS speaker_conversations_last_turn ON speaker_conversations (last_turn_at);

CREATE TABLE IF NOT EXISTS speaker_messages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id UUID NOT NULL REFERENCES speaker_conversations(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('member','lumogis')),
    content         TEXT NOT NULL CHECK (char_length(content) <= 4000),
    clean           BOOLEAN NOT NULL DEFAULT false,
    speaker_claim   JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (conversation_id, seq)
);

CREATE TABLE IF NOT EXISTS speaker_requests (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    kind             TEXT NOT NULL CHECK (kind IN ('answer','action')),
    state            TEXT NOT NULL DEFAULT 'open'
                     CHECK (state IN ('open','claimed','done','declined','expired','failed')),
    question         TEXT CHECK (question IS NULL OR char_length(question) <= 1000),
    action           JSONB,
    args_hash        TEXT,
    action_words     TEXT CHECK (action_words IS NULL OR char_length(action_words) <= 200),
    utterance        TEXT CHECK (utterance IS NULL OR char_length(utterance) <= 300),
    reason           TEXT CHECK (reason IS NULL OR reason IN ('read_outside','ask_mode')),
    token_id         UUID NOT NULL,
    satellite_id     TEXT,
    area_id          TEXT,
    candidates       TEXT[] NOT NULL,
    claimed_by       TEXT,
    claimed_at       TIMESTAMPTZ,
    conversation_id  TEXT,
    read_aloud_until TIMESTAMPTZ,
    read_aloud_at    TIMESTAMPTZ,
    expires_at       TIMESTAMPTZ NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((kind = 'action') = (action IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS speaker_requests_open
    ON speaker_requests (expires_at) WHERE state IN ('open','claimed');
CREATE INDEX IF NOT EXISTS speaker_requests_token_recent
    ON speaker_requests (token_id, kind, created_at);

-- Rollback:
--   DROP TABLE IF EXISTS speaker_requests, speaker_messages, speaker_conversations,
--       speaker_member_prefs, house_speakers, speaker_tokens;
--   DELETE FROM connector_permissions WHERE user_id = 'ha-speakers';
--   DELETE FROM schema_migrations WHERE filename = '107-house-speakers.sql';
