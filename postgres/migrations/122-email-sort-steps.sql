-- Moving a mail: every change of the sorting is a step, so that it can be listed and undone.
CREATE TABLE IF NOT EXISTS email_sort_step (
    id           BIGSERIAL PRIMARY KEY,
    user_id      TEXT NOT NULL DEFAULT 'default',
    source_id    UUID NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    -- moved: by the user; older: approved list; auto: a mail check, without asking;
    -- app: noticed in the user's own mail app
    kind         TEXT NOT NULL CHECK (kind IN ('moved', 'older', 'auto', 'app')),
    to_slug      TEXT NOT NULL,
    sender       TEXT NOT NULL DEFAULT '',   -- the one sender of all its mail, else ''
    rule_id      TEXT,                       -- the rule made from this step
    state        TEXT NOT NULL DEFAULT 'done' CHECK (state IN ('open', 'done', 'undoing', 'undone')),
    ask          BOOLEAN NOT NULL DEFAULT FALSE,  -- app: "always do this?" is unanswered
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_email_sort_step_user ON email_sort_step (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_email_sort_step_work ON email_sort_step (source_id) WHERE state IN ('open', 'undoing');

CREATE TABLE IF NOT EXISTS email_sort_step_item (
    step_id      BIGINT NOT NULL REFERENCES email_sort_step(id) ON DELETE CASCADE,
    signal_id    UUID NOT NULL REFERENCES signals(signal_id) ON DELETE CASCADE,
    -- how the mail was before
    prev_slug    TEXT NOT NULL,
    prev_extra   TEXT[] NOT NULL DEFAULT '{}',
    prev_folder  TEXT,                       -- NULL = the inbox
    prev_labeled BOOLEAN NOT NULL DEFAULT FALSE,
    prev_by_user BOOLEAN NOT NULL DEFAULT FALSE,  -- sorted_by_user from before
    -- how it should be now; category and further labels are read from signals
    want_folder  TEXT,                       -- NULL = the inbox, '' = the folder of its category, else this folder
    want_labeled BOOLEAN NOT NULL DEFAULT FALSE,
    state        TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done', 'left')),
    tries_left   INTEGER NOT NULL DEFAULT 3,
    PRIMARY KEY (step_id, signal_id)
);
CREATE INDEX IF NOT EXISTS idx_email_sort_step_item_signal ON email_sort_step_item (signal_id);

ALTER TABLE email_organize_log ADD COLUMN IF NOT EXISTS step_id BIGINT REFERENCES email_sort_step(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_email_organize_log_step ON email_organize_log (step_id) WHERE step_id IS NOT NULL;
ALTER TABLE signals
    ADD COLUMN IF NOT EXISTS sort_rule_id   TEXT,                            -- the rule that sorted this mail
    ADD COLUMN IF NOT EXISTS sorted_by_user BOOLEAN NOT NULL DEFAULT FALSE,  -- the user put it there: nothing re-sorts it
    ADD COLUMN IF NOT EXISTS own_folder     TEXT;   -- the user filed it here in their own mail app
-- Where the last look into this folder ended (moves made in the user's own mail app). NULL = not looked yet.
ALTER TABLE email_mailbox_folder ADD COLUMN IF NOT EXISTS seen_uid BIGINT, ADD COLUMN IF NOT EXISTS seen_uidvalidity BIGINT;
-- A Message-ID folded over two lines was stored with its line break.
UPDATE signals SET email_message_id = regexp_replace(email_message_id, E'[\r\n]+', '', 'g') WHERE email_message_id ~ E'[\r\n]';
UPDATE email_organize_log SET reverse_token = jsonb_set(reverse_token, '{message_id}',
    to_jsonb(regexp_replace(reverse_token->>'message_id', E'[\r\n]+', '', 'g')))
 WHERE reverse_token->>'message_id' ~ E'[\r\n]';

-- Rollback (manual; the project's migrations are apply-only):
-- ALTER TABLE email_organize_log DROP COLUMN step_id;
-- ALTER TABLE signals DROP COLUMN sort_rule_id, DROP COLUMN sorted_by_user, DROP COLUMN own_folder;
-- ALTER TABLE email_mailbox_folder DROP COLUMN seen_uid, DROP COLUMN seen_uidvalidity;
-- DROP TABLE email_sort_step_item, email_sort_step;
