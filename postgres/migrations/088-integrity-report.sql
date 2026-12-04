-- 088-integrity-report.sql (LUM-970): the stored cross-store integrity report.
-- A nightly or on-demand check compares the files on disk, the Postgres index and
-- the Qdrant points and stores what disagrees. Instance-level report tables;
-- user_id on a finding is the owner of the row it points at (for actions), not a
-- tenancy column. The report only describes: nothing here deletes or repairs data.
--
-- Rollback: DROP TABLE IF EXISTS integrity_findings; DROP TABLE IF EXISTS integrity_runs;
--           DELETE FROM app_settings WHERE key = 'integrity_checksum_cursor';
CREATE TABLE IF NOT EXISTS integrity_runs (
    id           BIGSERIAL   PRIMARY KEY,
    mode         TEXT        NOT NULL CHECK (mode IN ('full','recheck')),
    trigger      TEXT        NOT NULL CHECK (trigger IN ('schedule','admin')),
    started_by   TEXT        NULL,           -- admin user id for trigger='admin'
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at  TIMESTAMPTZ NULL,
    status       TEXT        NOT NULL DEFAULT 'running'
                 CHECK (status IN ('running','done','failed','interrupted')),
    counts       JSONB       NOT NULL DEFAULT '{}'::jsonb,
    error        TEXT        NULL
);
CREATE INDEX IF NOT EXISTS integrity_runs_started_idx ON integrity_runs (started_at DESC);

CREATE TABLE IF NOT EXISTS integrity_findings (
    id                     BIGSERIAL   PRIMARY KEY,
    kind                   TEXT        NOT NULL CHECK (kind IN
                           ('file_untracked','file_missing','document_no_vectors',
                            'vectors_orphaned','checksum_mismatch')),
    area                   TEXT        NOT NULL,   -- uploads|captures|inbox|workspace_other|library|documents|conversations
    ref                    TEXT        NOT NULL,   -- natural key: a path, capture_attachment:<id>, file_index:<id>, qdrant:<collection>:<id>
    path                   TEXT        NULL,
    file_index_id          INTEGER     NULL,
    capture_attachment_id  UUID        NULL,
    capture_id             UUID        NULL,
    qdrant_collection      TEXT        NULL,
    qdrant_point_id        TEXT        NULL,
    user_id                TEXT        NULL,
    detail                 JSONB       NOT NULL DEFAULT '{}'::jsonb,
    first_seen_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_run_id            BIGINT      NULL REFERENCES integrity_runs(id) ON DELETE SET NULL,
    resolved_at            TIMESTAMPTZ NULL,
    UNIQUE (kind, ref)
);
CREATE INDEX IF NOT EXISTS integrity_findings_open_idx
    ON integrity_findings (kind, id) WHERE resolved_at IS NULL;
-- The default list (open, no kind, ORDER BY id DESC) and the resolved list.
CREATE INDEX IF NOT EXISTS integrity_findings_open_id_idx
    ON integrity_findings (id) WHERE resolved_at IS NULL;
CREATE INDEX IF NOT EXISTS integrity_findings_resolved_idx
    ON integrity_findings (resolved_at) WHERE resolved_at IS NOT NULL;
