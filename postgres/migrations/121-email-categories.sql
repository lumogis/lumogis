-- Labels live inside a category. parent: '' = is a category, NULL = the default (built-in: from
-- the code; the user's own: a label in 'admin'). hint: what belongs here, for the sorting.
ALTER TABLE email_category_taxonomy ADD COLUMN IF NOT EXISTS hint TEXT;
DO $$ BEGIN
  -- Only once: later, switching one of these off is the user's choice.
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema()
                 AND table_name = 'email_category_taxonomy' AND column_name = 'parent') THEN
    ALTER TABLE email_category_taxonomy ADD COLUMN parent TEXT;
    -- An own label with this slug becomes the new category, which must start switched on.
    UPDATE email_category_taxonomy SET enabled = TRUE WHERE slug IN ('admin', 'updates');
  END IF;
END $$;
-- Rows that only stored the old default name (switched off or re-ordered, not renamed).
UPDATE email_category_taxonomy SET label = 'People' WHERE slug = 'family_personal' AND label = 'Family & personal';
UPDATE email_category_taxonomy SET label = 'Offers' WHERE slug = 'promotional_bulk' AND label = 'Promotional / bulk';

ALTER TABLE signals ADD COLUMN IF NOT EXISTS extra_labels TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE email_cleanup_item
    ADD COLUMN IF NOT EXISTS extra_labels          TEXT[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS previous_extra_labels TEXT[] NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS email_mailbox_folder (
    source_id  UUID NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    user_id    TEXT NOT NULL DEFAULT 'default',
    slug       TEXT NOT NULL,
    path       TEXT NOT NULL,             -- the full name on the server
    status     TEXT NOT NULL CHECK (status IN ('made', 'chosen', 'wanted', 'ask', 'refused')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (source_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_email_mailbox_folder_user ON email_mailbox_folder (user_id);
-- Moving old "Lumogis/" mail: the last organize-log row looked at. NULL = nobody asked for it.
ALTER TABLE sources ADD COLUMN IF NOT EXISTS organize_rehome_after BIGINT;

-- Rollback (manual DDL; the migration runner is apply-only):
-- DROP TABLE IF EXISTS email_mailbox_folder;
-- ALTER TABLE sources DROP COLUMN organize_rehome_after;
-- ALTER TABLE email_cleanup_item DROP COLUMN extra_labels, DROP COLUMN previous_extra_labels;
-- ALTER TABLE signals DROP COLUMN extra_labels;
-- ALTER TABLE email_category_taxonomy DROP COLUMN parent, DROP COLUMN hint;
