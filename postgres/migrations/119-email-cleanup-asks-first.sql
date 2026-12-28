-- The clean-up asks before it labels or moves anything: what it proposes per mail and why,
-- which operations are still to do, and the choices kept for new mail.
ALTER TABLE email_cleanup_item
    ADD COLUMN IF NOT EXISTS previous_category TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS reason            TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS rule_id           TEXT,
    ADD COLUMN IF NOT EXISTS label_tries_left  SMALLINT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS move_tries_left   SMALLINT NOT NULL DEFAULT 0;
-- A clean-up that is filing mail during the update goes on.
UPDATE email_cleanup_item i SET move_tries_left = 3 FROM email_cleanup_job j
 WHERE j.id = i.job_id AND j.state = 'executing'
   AND j.approved_actions @> jsonb_build_array(jsonb_build_object('category', i.category, 'move', TRUE));
CREATE INDEX IF NOT EXISTS idx_email_cleanup_item_url ON email_cleanup_item (signal_url);
ALTER TABLE email_cleanup_job ADD COLUMN IF NOT EXISTS remember BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS not_changed INT NOT NULL DEFAULT 0;
-- organize_label_categories NULL = every category, as before. organize_existing_at says per
-- operation ("label", "move") when existing mail was last asked for.
ALTER TABLE sources
    ADD COLUMN IF NOT EXISTS organize_label_categories JSONB,
    ADD COLUMN IF NOT EXISTS organize_category_since   JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS organize_existing_at      JSONB NOT NULL DEFAULT '{}'::jsonb;
-- Mail that an undone clean-up put back, and that was not asked for again since, stays put.
UPDATE sources src SET organize_existing_at =
    CASE WHEN organize_label_enabled THEN jsonb_build_object('label', NOW()) ELSE '{}'::jsonb END
    || CASE WHEN organize_folder_enabled THEN jsonb_build_object('move', LEAST(NOW(), (
        SELECT MIN(t.reversed_at) - INTERVAL '1 second' FROM email_organize_log t
         WHERE t.source_id = src.id AND t.op = 'move' AND t.cleanup_job_id IS NOT NULL
           AND t.reverse_token->>'resort' IS NULL))) ELSE '{}'::jsonb END
 WHERE organize_since = 'epoch' AND (organize_label_enabled OR organize_folder_enabled);
CREATE INDEX IF NOT EXISTS idx_email_organize_log_taken_back
    ON email_organize_log (source_id, md5(reverse_token->>'message_id')) WHERE reversed_at IS NOT NULL;

-- Rollback (manual DDL; the migration runner is apply-only):
-- DROP INDEX IF EXISTS idx_email_organize_log_taken_back, idx_email_cleanup_item_url;
-- ALTER TABLE sources DROP COLUMN organize_label_categories, DROP COLUMN organize_category_since,
--     DROP COLUMN organize_existing_at;
-- ALTER TABLE email_cleanup_job DROP COLUMN remember, DROP COLUMN not_changed;
-- ALTER TABLE email_cleanup_item DROP COLUMN previous_category, DROP COLUMN reason,
--     DROP COLUMN rule_id, DROP COLUMN label_tries_left, DROP COLUMN move_tries_left;
