-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
-- Questions the old duplicate search asked: nearly all wrong, many doubled. The next
-- weekly check asks the real ones again. "Different" answers (known_distinct_entity_pairs)
-- and decisions already made (review_decisions) are not touched.
--
-- Rollback: DROP INDEX review_queue_pair_once; the deleted questions come back with a check.

-- An older graph service could add a row between the clean-up and the index.
LOCK TABLE review_queue IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM review_queue WHERE reason LIKE 'Splink dedup prob=%';
DELETE FROM dedup_candidates;

-- Rows that can't be shown or decided.
DELETE FROM review_queue
 WHERE candidate_a_id IS NULL OR candidate_b_id IS NULL OR candidate_a_id = candidate_b_id;

-- Any other question: one row per pair, the oldest stays.
DELETE FROM review_queue newer USING review_queue older
 WHERE newer.id > older.id
   AND LEAST(newer.candidate_a_id, newer.candidate_b_id) = LEAST(older.candidate_a_id, older.candidate_b_id)
   AND GREATEST(newer.candidate_a_id, newer.candidate_b_id) = GREATEST(older.candidate_a_id, older.candidate_b_id);

-- A pair already answered "Different".
DELETE FROM review_queue q USING known_distinct_entity_pairs d
 WHERE d.entity_id_a = LEAST(q.candidate_a_id, q.candidate_b_id)
   AND d.entity_id_b = GREATEST(q.candidate_a_id, q.candidate_b_id);

CREATE UNIQUE INDEX IF NOT EXISTS review_queue_pair_once
    ON review_queue (LEAST(candidate_a_id, candidate_b_id), GREATEST(candidate_a_id, candidate_b_id));
