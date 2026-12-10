-- Migration 097: pinned notes, and a tick is not an edit (LUM-977 step 3).
--
-- Purpose: `pinned_at` keeps a note at the top of the notes page. `updated_at`
-- stays the note's edit time, and ticking or unticking a checklist item
-- (`- [ ] ` <-> `- [x] ` at a line start) no longer moves it. The text test
-- below is the one place that rule lives; the web app only mirrors it to place
-- an acknowledged save in its cached list.
--
-- Re-run safety: idempotent.
--
-- Rollback (an older Core image also runs fine without it):
--   DROP INDEX IF EXISTS captures_user_pinned_updated_idx;
--   DROP TRIGGER IF EXISTS set_captures_updated_at ON captures;
--   CREATE TRIGGER set_captures_updated_at
--     BEFORE UPDATE ON captures
--     FOR EACH ROW
--     WHEN (OLD.title IS DISTINCT FROM NEW.title OR OLD.text IS DISTINCT FROM NEW.text
--           OR OLD.url IS DISTINCT FROM NEW.url OR OLD.tags IS DISTINCT FROM NEW.tags
--           OR OLD.capture_type IS DISTINCT FROM NEW.capture_type)
--     EXECUTE FUNCTION update_updated_at_column();
--   ALTER TABLE captures DROP COLUMN IF EXISTS pinned_at;

ALTER TABLE captures ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ;

-- 096's column list is kept; only the text test ignores ticks. 'n' makes ^ match
-- after every newline.
DROP TRIGGER IF EXISTS set_captures_updated_at ON captures;
CREATE TRIGGER set_captures_updated_at
  BEFORE UPDATE ON captures
  FOR EACH ROW
  WHEN (OLD.title IS DISTINCT FROM NEW.title
        OR regexp_replace(OLD.text, '^- \[[xX]\]', '- [ ]', 'gn')
           IS DISTINCT FROM regexp_replace(NEW.text, '^- \[[xX]\]', '- [ ]', 'gn')
        OR OLD.url IS DISTINCT FROM NEW.url OR OLD.tags IS DISTINCT FROM NEW.tags
        OR OLD.capture_type IS DISTINCT FROM NEW.capture_type)
  EXECUTE FUNCTION update_updated_at_column();

-- The notes page order: pinned first, newest edit first, per member.
CREATE INDEX IF NOT EXISTS captures_user_pinned_updated_idx
    ON captures (user_id, (pinned_at IS NULL), updated_at DESC, id DESC);
