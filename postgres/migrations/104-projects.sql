-- Migration 104: projects (LUM-1040). Additive and idempotent.
-- A project groups chats, holds Library file links and instructions, and is a memory
-- boundary for chat recall. A chat points at its project (web_conversations.project_id);
-- a project file is a chat_attachments row with project_id set (the source file_index id).
CREATE TABLE IF NOT EXISTS projects (
    project_id    UUID PRIMARY KEY,
    user_id       TEXT NOT NULL DEFAULT 'default',
    name          TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
    instructions  TEXT NOT NULL DEFAULT '' CHECK (char_length(instructions) <= 2000),
    scope         TEXT NOT NULL DEFAULT 'personal' CHECK (scope IN ('personal', 'shared')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects (user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_projects_shared ON projects (updated_at DESC) WHERE scope = 'shared';

ALTER TABLE web_conversations
    ADD COLUMN IF NOT EXISTS project_id UUID NULL REFERENCES projects(project_id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_web_conversations_project
    ON web_conversations (project_id, user_id) WHERE project_id IS NOT NULL;

ALTER TABLE chat_attachments
    ADD COLUMN IF NOT EXISTS project_id UUID NULL REFERENCES projects(project_id) ON DELETE CASCADE;
ALTER TABLE chat_attachments DROP CONSTRAINT IF EXISTS chat_attachments_project_shape;
ALTER TABLE chat_attachments ADD CONSTRAINT chat_attachments_project_shape CHECK (
    project_id IS NULL
    OR (source = 'library' AND conversation_id IS NULL AND message_id IS NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS chat_attachments_project_document_uniq
    ON chat_attachments (project_id, document_id) WHERE project_id IS NOT NULL;
-- The CHECK is validated in the same statement; every row has project_id NULL at this
-- point, so validation is one pass over a small table under a brief lock (no NOT VALID).
-- document_id of a project row is the document's SOURCE file_index id.

-- Rollback: old Core images ignore all three; `make rollback` needs no SQL. An old image
-- also ignores project_id entirely: project chats answer as ordinary chats (no boundary,
-- no project instructions or files). Project file rows (conversation_id IS NULL) older
-- than 24 h would be deleted by the OLD sweep, which does not know project_id: a rollback
-- loses project file links, never Library documents. By hand:
--   ALTER TABLE chat_attachments DROP CONSTRAINT IF EXISTS chat_attachments_project_shape;
--   DROP INDEX IF EXISTS chat_attachments_project_document_uniq;
--   ALTER TABLE chat_attachments DROP COLUMN IF EXISTS project_id;   -- removes project file links
--   DROP INDEX IF EXISTS idx_web_conversations_project;
--   ALTER TABLE web_conversations DROP COLUMN IF EXISTS project_id;
--   DROP TABLE IF EXISTS projects;
-- Order with migration 101's rollback block: run THIS block first. 101's block drops
-- chat_attachments.source, which this CHECK references.
