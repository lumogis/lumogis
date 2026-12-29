-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 131: files Lumogis looked at but has no document for, with the reason.
-- A note for the member. Nothing asks it whether to read a file.

BEGIN;

CREATE TABLE IF NOT EXISTS unread_files (
    id          BIGSERIAL PRIMARY KEY,
    user_id     TEXT NOT NULL,
    file_path   TEXT NOT NULL,
    reason      TEXT NOT NULL CHECK (reason IN ('too_large', 'no_text', 'blocked', 'unreadable')),
    size_bytes  BIGINT,
    noted_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, file_path)
);

-- Uploads from before: finished jobs whose file became no document and was not deleted.
-- 'default' is the account of an install from before sign-in; it has no users row.
INSERT INTO unread_files (user_id, file_path, reason, noted_at)
SELECT DISTINCT ON (j.user_id, j.payload->>'stored_path')
       j.user_id,
       j.payload->>'stored_path',
       CASE WHEN j.progress_message = 'No text could be read, so it isn''t in your Library'
            THEN 'no_text' ELSE 'unreadable' END,
       COALESCE(j.finished_at, j.enqueued_at)
  FROM user_batch_jobs j
 WHERE j.kind = 'ingest_upload'
   AND j.status IN ('done', 'dead')
   AND COALESCE(j.payload->>'stored_path', '') <> ''
   AND (j.user_id = 'default' OR EXISTS (SELECT 1 FROM users u WHERE u.id = j.user_id))
   AND NOT EXISTS (SELECT 1 FROM file_index f
                    WHERE f.user_id = j.user_id AND f.file_path = j.payload->>'stored_path')
   AND NOT EXISTS (SELECT 1 FROM purged_documents p
                    WHERE p.user_id = j.user_id AND p.file_path = j.payload->>'stored_path')
 ORDER BY j.user_id, j.payload->>'stored_path', j.id DESC
ON CONFLICT (user_id, file_path) DO NOTHING;

COMMIT;

-- Rollback (manual; the project's migrations are apply-only):
-- DROP TABLE unread_files;
