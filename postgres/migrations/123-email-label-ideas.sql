-- The household topic a mail seems to be about. NULL = not looked at, '' = none.
ALTER TABLE signals ADD COLUMN IF NOT EXISTS label_idea TEXT;
-- Suggestions the user turned down. key = topic, or 'from:' and the company's domain.
CREATE TABLE IF NOT EXISTS email_label_turned_down (
    user_id    TEXT NOT NULL DEFAULT 'default',
    key        TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, key)
);

-- Rollback (manual; the project's migrations are apply-only):
-- DROP TABLE email_label_turned_down;
-- ALTER TABLE signals DROP COLUMN label_idea;
