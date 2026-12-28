# ADR-392: One edge per key after an entity merge, and repair only on request

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-569, LUM-1122
**Amends:** ADR 151 (point 8: shortest path is now filtered by validity)

## Context
Merging two entries duplicated graph edges that carry no `evidence_id`, and matched nodes by an id that two members can share, so an entry could be linked to another member's document. Temporal stamps were written one edge at a time.

## Decision
- A merge moves edges by internal node id. Edges without `evidence_id` are merged by start, type and end; `MENTIONS` by `evidence_id`. An edge to another member's node is not moved, and an edge from before `user_id` was written is kept and stamped.
- The losing entry's node is deleted only once every link has moved. Otherwise it stays, and the daily clean-up finishes the merge from its Postgres record. If those records can't be read, that pass deletes no personal nodes.
- `co_occurrence_count` keeps the larger value and is recounted from Postgres.
- Temporal stamps go out 500 at a time through a map parameter, and one module owns the Cypher for "the earliest date wins".
- With temporal validity on, `shortest_path` looks at the 25 shortest paths and answers "no path" if each uses a superseded or expired edge.
- Links left by older merges are repaired only when an admin asks: a preview returns a code, and applying needs that code. Only certain damage is changed; the rest is counted. The preview shows ids and kinds, never names or file paths. There is no undo.

## Alternatives considered
- **`UNWIND` with a match on the edge id:** not chosen; FalkorDB has no edge-by-id lookup and rescans every edge per row (about 8 s against 10 ms for 500 rows on 30,000 edges).
- **Adding the two counts together:** not chosen; it counts shared evidence twice.
- **Dropping the second property on `SUPERSEDES`:** not chosen; `evidence_id` is the fixed merge key and `invalidated_edge_uid` is the documented name.

## Consequences
**Easier:** one pair has one edge and one validity interval after a merge, and a first backfill of 30,000 edges took 2.2 s.
**Harder:** until the clean-up has run, an entry whose merge failed halfway can still show up in graph answers. A valid path beyond the 25 shortest is reported as "no path".
**Future work must know:** never match graph nodes by `lumogis_id` alone.

## Revisit conditions
- FalkorDB gains an edge-by-id lookup.
- "No path" answers prove wrong in practice.
- Links the repair only counts turn out to matter.

## Tracker linkage
- LUM-569 (with LUM-568 folded in), LUM-1122.

## Testing retrospective
- Live tests on real FalkorDB and Postgres: `test_graph_temporal_writes_live.py`, `test_graph_merge_repair_live.py`, `test_graph_merge_undo_falkordb_live.py`. The repair has not run on a real household graph.

## Status history
- 2026-12-23: Finalised by retrospective, after the code was merged. There was no written plan.

## Amendments

* **2026-12-23:** A double link whose two copies point in opposite directions is neither repaired nor counted by the repair.
