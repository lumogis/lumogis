-- Migration 112: the family folder as a household source (LUM-891).
-- Additive only. Without a row in library_spaces every install behaves as before.
-- The account columns are not called user_id on purpose: these rows describe folders of the
-- household, and must outlive the account. If deleting an admin also deleted their
-- "only me" folders, the next run would share the files in them.
CREATE TABLE IF NOT EXISTS library_spaces (
    space      TEXT PRIMARY KEY,                 -- 'family' today; more spaces may follow
    mode       TEXT NOT NULL CHECK (mode IN ('family', 'private')),
    path       TEXT,                             -- the folder inside the container
    owner_user_id TEXT NOT NULL,                 -- the account that owns the indexed documents
    updated_by TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_checked_at TIMESTAMPTZ,
    held_removals   INTEGER NOT NULL DEFAULT 0,  -- missing documents kept until an admin confirms
    CHECK (mode = 'private' OR path IS NOT NULL)
);

-- Subfolders an admin keeps to themselves ("only me").
CREATE TABLE IF NOT EXISTS library_private_folders (
    path       TEXT PRIMARY KEY,
    kept_by    TEXT NOT NULL,                    -- the admin's account
    folder_id  TEXT NOT NULL,                    -- inode; tells a new folder of the same name
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- On a shared copy: NULL = a person shared it, 'pending'/'done' = the folder shares it.
ALTER TABLE file_index ADD COLUMN IF NOT EXISTS folder_share TEXT;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'file_index_folder_share_check') THEN
        ALTER TABLE file_index ADD CONSTRAINT file_index_folder_share_check
            CHECK (folder_share IN ('pending', 'done'));
    END IF;
END $$;
-- On a source row: the file's time and size when it was last read completely.
ALTER TABLE file_index ADD COLUMN IF NOT EXISTS source_mtime_ns BIGINT;
ALTER TABLE file_index ADD COLUMN IF NOT EXISTS source_size BIGINT;

-- A note made "for Family" before it has words is shared once it has some.
ALTER TABLE captures ADD COLUMN IF NOT EXISTS share_when_ready BOOLEAN NOT NULL DEFAULT FALSE;

-- Rollback (documents the folder shared must be unshared first, or they stay shared):
--   DROP TABLE IF EXISTS library_private_folders;
--   DROP TABLE IF EXISTS library_spaces;
--   ALTER TABLE file_index DROP COLUMN IF EXISTS folder_share,
--       DROP COLUMN IF EXISTS source_mtime_ns, DROP COLUMN IF EXISTS source_size;
--   ALTER TABLE captures DROP COLUMN IF EXISTS share_when_ready;
--   DELETE FROM schema_migrations WHERE filename = '112-family-folder.sql';
