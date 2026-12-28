-- Migration 100: mark an entry whose mentions moved away, for the graph prune
--
-- When mentions (or the typed links that came from them) move from one entry to
-- another without a merge record (splitting an entry, moving mentions by hand),
-- the graph still holds the old links on the first entry. The member write sets
-- this timestamp on the entry that lost mentions; the graph's reconcile pass
-- treats a marked entry as stale, prunes it and clears the mark.
-- Nullable, no default, no index. Idempotent: safe to run twice. An older Core
-- and graph service ignore the column.

ALTER TABLE entities ADD COLUMN IF NOT EXISTS graph_prune_pending_at TIMESTAMPTZ;

-- Rollback: ALTER TABLE entities DROP COLUMN IF EXISTS graph_prune_pending_at;
