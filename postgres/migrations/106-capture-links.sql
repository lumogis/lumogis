-- Migration 106 (LUM-1102): pages behind links saved in notes.
-- One row per link a note holds (at most three), with the page's words, title, site and
-- publish date once Core has read it, or the reason it could not. Page text is the
-- member's own data: it goes in the member export and the default-user remap, and it
-- cascades with the note. No BEGIN/COMMIT: the runner wraps the file. Idempotent.
-- Relies on pg_trgm and btree_gin (created by 103-web-chat-search-trgm.sql).
CREATE TABLE IF NOT EXISTS capture_links (
    id               UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    capture_id       UUID        NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    user_id          TEXT        NOT NULL DEFAULT 'default',
    url              TEXT        NOT NULL CHECK (char_length(url) <= 2048),
    position         SMALLINT    NOT NULL CHECK (position BETWEEN 0 AND 2),
    state            TEXT        NOT NULL DEFAULT 'waiting'
                                 CHECK (state IN ('waiting', 'read', 'not_read')),
    reason           TEXT        CHECK (reason IS NULL OR reason IN (
                                     'privacy_level', 'refused', 'unreachable', 'too_large',
                                     'not_a_page', 'bot_challenge', 'login_wall', 'cookie_wall',
                                     'error_page', 'needs_javascript', 'too_little_text', 'busy',
                                     'failed', 'private_link')),
    page_title       TEXT        CHECK (page_title IS NULL OR char_length(page_title) <= 300),
    page_site        TEXT        CHECK (page_site IS NULL OR char_length(page_site) <= 200),
    page_published   DATE,
    page_text        TEXT        CHECK (page_text IS NULL OR char_length(page_text) <= 100000),
    member_asked     BOOLEAN     NOT NULL DEFAULT false,
    read_at          TIMESTAMPTZ,
    recall_state     TEXT        NOT NULL DEFAULT 'current'
                                 CHECK (recall_state IN ('current', 'catching_up')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- NOTE: a btree entry is limited to about 2.7 KB, and the URL CHECK counts characters; a
    -- 2048-character non-ASCII URL could exceed it (that note's link rows would fail to insert).
    UNIQUE (capture_id, url),
    -- Deferred: stale removal and re-numbering run in one transaction.
    CONSTRAINT capture_links_position_unique UNIQUE (capture_id, position)
        DEFERRABLE INITIALLY DEFERRED,
    -- A read page has text and no reason; anything else has no text.
    CHECK ((state = 'read' AND page_text IS NOT NULL AND reason IS NULL)
        OR (state = 'not_read' AND page_text IS NULL AND reason IS NOT NULL)
        OR (state = 'waiting' AND page_text IS NULL AND reason IS NULL))
);
CREATE INDEX IF NOT EXISTS capture_links_user_capture_idx ON capture_links (user_id, capture_id);
-- Notes search ILIKE arm (precedent: 103-web-chat-search-trgm.sql).
CREATE INDEX IF NOT EXISTS capture_links_search_trgm_idx
    ON capture_links USING GIN (user_id, page_text gin_trgm_ops, page_title gin_trgm_ops)
    WHERE state = 'read';
-- Rollback:
--   DROP TABLE IF EXISTS capture_links;
--   DELETE FROM schema_migrations WHERE filename = '106-capture-links.sql';
--   Page points in Qdrant (payload kind = 'note_link') are then orphans: delete them with
--   a Qdrant delete-by-filter on kind = 'note_link', or let the integrity report list them.
