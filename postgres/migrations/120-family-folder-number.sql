-- SPDX-License-Identifier: AGPL-3.0-only
-- Migration 120: know the family folder again.
-- The inode number the family folder had when files were last read from it. An empty folder
-- with another number is the mount point of a disk that is not connected, not a folder
-- someone emptied. '' = not known yet, which counts as "not the same folder".
-- Additive; an older Core ignores it.
-- Rollback (manual): ALTER TABLE library_spaces DROP COLUMN IF EXISTS folder_id;
ALTER TABLE library_spaces ADD COLUMN IF NOT EXISTS folder_id TEXT NOT NULL DEFAULT '';
