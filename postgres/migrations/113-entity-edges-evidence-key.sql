-- Migration 113: a relation keeps every memory that states it (LUM-1131).
--
-- `entity_edges` was unique on (user_id, bank, src, dst, relation_type), so a
-- relation kept only the first memory that stated it as evidence. Correcting or
-- forgetting that memory archived the row, and the archived row then blocked the
-- relation for good. `evidence_id` joins the key: one row per relation and
-- evidence, and a relation is active while one of its rows is.
--
-- NULLS NOT DISTINCT (Postgres 15+; Lumogis ships 16) keeps one row per relation
-- for rows without evidence, as before.
--
-- The new key is wider, so no existing row can violate it and no data changes.
-- Its prefix serves the "does another row still state this?" lookup.
-- The old constraint is found by its columns, not by its generated name.
-- Safe to run twice.
DO $$
DECLARE c record;
BEGIN
    FOR c IN
        SELECT k.conname FROM pg_constraint k
        WHERE k.conrelid = 'entity_edges'::regclass
          AND k.contype = 'u'
          AND (SELECT array_agg(a.attname::text ORDER BY a.attname::text)
                 FROM pg_attribute a
                WHERE a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey))
              = ARRAY['bank', 'dst_entity_id', 'relation_type', 'src_entity_id', 'user_id']
    LOOP
        EXECUTE format('ALTER TABLE entity_edges DROP CONSTRAINT %I', c.conname);
    END LOOP;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'entity_edges'::regclass
          AND conname = 'entity_edges_relation_evidence_key'
    ) THEN
        ALTER TABLE entity_edges ADD CONSTRAINT entity_edges_relation_evidence_key
            UNIQUE NULLS NOT DISTINCT
            (user_id, bank, src_entity_id, dst_entity_id, relation_type, evidence_id);
    END IF;
END $$;
-- Rollback: a Core from before this migration needs the old key. Keep one row per
-- relation (an active one first), then:
--   ALTER TABLE entity_edges DROP CONSTRAINT entity_edges_relation_evidence_key;
--   ALTER TABLE entity_edges
--       ADD UNIQUE (user_id, bank, src_entity_id, dst_entity_id, relation_type);
--   DELETE FROM schema_migrations WHERE filename = '113-entity-edges-evidence-key.sql';
