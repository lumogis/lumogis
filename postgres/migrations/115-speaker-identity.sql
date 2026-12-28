-- LUM-1111: a speaker that knows who is asking. The household's switch, each member's link and
-- choice, the last enrolment time per voiceprint, and a 30-day log of decisions (signals only,
-- never words or audio). Everything starts off and in trial mode. Idempotent; the runner wraps it
-- in a transaction. Old images ignore all of it.

CREATE TABLE IF NOT EXISTS speaker_member_identity (
    user_id                 TEXT PRIMARY KEY,
    -- An admin links these three; the rest is the member's.
    ha_person_entity        TEXT UNIQUE,
    presence_entity         TEXT UNIQUE,
    voiceprint_entity       TEXT UNIQUE,
    enabled                 BOOLEAN NOT NULL DEFAULT FALSE,
    notify                  BOOLEAN NOT NULL DEFAULT TRUE,
    confirmed_count         INTEGER,
    confirmed_enrolment_at  TIMESTAMPTZ,
    confirmed_at            TIMESTAMPTZ,
    trial_started_at        TIMESTAMPTZ,
    trial_failed_at         TIMESTAMPTZ,
    live_since              TIMESTAMPTZ,
    test_window             TEXT CHECK (test_window IN ('live', 'recording')),
    test_window_until       TIMESTAMPTZ,
    owner_tests             JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT speaker_member_identity_enabled_needs_link CHECK (
        NOT enabled OR (ha_person_entity IS NOT NULL AND presence_entity IS NOT NULL
                        AND voiceprint_entity IS NOT NULL AND confirmed_at IS NOT NULL))
);

-- When each voiceprint's enrolment switch may last have been on, as the Home Assistant component
-- reported it. No user_id: keyed by a Home Assistant entity.
CREATE TABLE IF NOT EXISTS speaker_identity_voiceprint (
    voiceprint_entity  TEXT PRIMARY KEY,
    enrolment_last_on  TIMESTAMPTZ NOT NULL,
    reported_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS speaker_identity_household (
    id                   SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    voice_source         TEXT NOT NULL DEFAULT 'none' CHECK (voice_source IN ('none', 'voxprint')),
    trial_mode           BOOLEAN NOT NULL DEFAULT TRUE,
    last_tts_disk_cache  BOOLEAN,
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO speaker_identity_household (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

-- user_id is nullable on purpose: NULL is a voice nobody turned this on for, and no default could
-- file a stranger's turn under a member.
CREATE TABLE IF NOT EXISTS speaker_identity_log (
    id                BIGSERIAL PRIMARY KEY,
    user_id           TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    satellite_id      TEXT NOT NULL,
    voice_entity_id   TEXT,
    observed_at       TIMESTAMPTZ,  -- NULL when there was no usable reading, or a reused one
    decision          TEXT NOT NULL CHECK (decision IN ('identified', 'not_identified')),
    reason            TEXT NOT NULL,
    live              BOOLEAN NOT NULL,
    policy_version    INTEGER NOT NULL,
    score             REAL,
    runner_up         REAL,
    speech_seconds    REAL,
    voice_wait_ms     INTEGER,
    phone_area_match  BOOLEAN,
    phone_distance_m  REAL,
    phone_age_s       REAL,
    tts_disk_cache    BOOLEAN,
    test_run          BOOLEAN NOT NULL DEFAULT FALSE,
    review            TEXT CHECK (review IN ('me', 'not_me', 'test')),
    reviewed_at       TIMESTAMPTZ
);
-- One reading identifies one turn.
CREATE UNIQUE INDEX IF NOT EXISTS uq_speaker_log_reading
    ON speaker_identity_log (voice_entity_id, observed_at) WHERE observed_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_speaker_log_user ON speaker_identity_log (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_speaker_log_created ON speaker_identity_log (created_at);

ALTER TABLE house_speakers ADD COLUMN IF NOT EXISTS personal_answers BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE house_speakers ADD COLUMN IF NOT EXISTS tested_at TIMESTAMPTZ;
ALTER TABLE house_speakers ADD COLUMN IF NOT EXISTS tested_voice_entity TEXT;

-- Whose turn a line of the ten-minute voice conversation copy belongs to; NULL = the household.
ALTER TABLE speaker_messages ADD COLUMN IF NOT EXISTS user_id TEXT;

-- Rollback:
--   DROP TABLE IF EXISTS speaker_identity_log, speaker_identity_household,
--       speaker_identity_voiceprint, speaker_member_identity;
--   ALTER TABLE house_speakers DROP COLUMN IF EXISTS personal_answers,
--       DROP COLUMN IF EXISTS tested_at, DROP COLUMN IF EXISTS tested_voice_entity;
--   DELETE FROM speaker_messages WHERE user_id IS NOT NULL;  -- before old code reads history
--   ALTER TABLE speaker_messages DROP COLUMN IF EXISTS user_id;
--   DELETE FROM schema_migrations WHERE filename = '115-speaker-identity.sql';
