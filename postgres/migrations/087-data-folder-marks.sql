-- 087-data-folder-marks.sql (LUM-970): which Lumogis data folders have been marked.
-- Core writes a hidden .lumogis-folder marker into each data folder and records
-- the marker id here. At start-up a marked folder whose marker is gone (a disk or
-- folder that is not mounted) makes Core refuse to boot instead of starting empty.
-- Instance-level (not user-scoped), like instance_setup (085).
--
-- Rollback: DROP TABLE IF EXISTS data_folder_marks;  (nothing references it)
CREATE TABLE IF NOT EXISTS data_folder_marks (
    folder_id  TEXT        PRIMARY KEY
               CHECK (folder_id IN ('workspace','uploads','captures','inbox','backups')),
    mark_id    UUID        NOT NULL,
    path       TEXT        NOT NULL,
    marked_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    reset_at   TIMESTAMPTZ NULL
);
