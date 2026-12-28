# ADR-381: A relation keeps every memory that states it (LUM-1131)
**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** plan and independent critique; one evidence or several was left open by the issue
**Finalised by:** verification 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-1131
**Amends:** ADR 128 (what a repeated relation does), ADR 234 (merge steps 2 to 4)

## Context

`entity_edges` was unique on `(user_id, bank, src, dst, relation_type)`, so a relation kept only the first memory that stated it as its evidence. `update_observation` adds the new memory and then archives everything the old one stated. When both stated the same relation, the new statement was a no-op on the old row, and then that row was archived. The archived row kept blocking the key, so the relation could not be stated again by a memory or by `add_relation`, while both reported success. `forget` had the same effect when a second memory stated the relation. `store_edge` also copied an archived relation back into the graph.

## Decision

1. **`evidence_id` joins the unique key** (migration 113, `UNIQUE NULLS NOT DISTINCT`). There is one row per relation and evidence. A relation is active while at least one of its rows is.
2. **The graph keeps one edge per relation.** `purge_graph_projections_for_edges` deletes it only when Postgres has no active row left, and asks again after the delete. A row written in between gets its edge back at once, or loses its stamp so the reconcile pass attaches it (that pass leaves out typed `RELATES_TO` edges, so for that type a lost edge stays missing from the graph; Postgres is right). An archived row is never projected.
3. **`add_relation` stays stored once.** A repeat reuses the evidence of the earlier explicit statement. A relation that only a memory states gets its own explicit row, so it outlives that memory.
4. **Merge, undo and split compare the evidence too** (`IS NOT DISTINCT FROM`). A merge drops a row as a double only when the same memory stated the relation for both entries. An undo does not make a relation current again when its memory was put aside after the merge.
5. **The contradiction judge sees each relation once, before the memory texts.** Its verdict still archives every row of the relation, because it says the fact itself is out of date.

## Alternatives considered

- **One evidence, handed over on conflict.** Not chosen: it repairs the correction, but forgetting the newest of two memories still loses the relation, and recall finds only one of them.
- **A child table for evidence.** Not chosen: the same behaviour, but recall, merge, undo, split, export, member remap and entry delete would each need to know a second table. Every reader already asked for active rows by evidence.
- **Bringing back what was lost.** Not possible: no row says that the newer memory stated the relation.

## Consequences

- Recall's graph search now finds every memory that states a relation, not only the first.
- Two memories that state one relation return different relation ids. No tool takes a relation id as input.
- This holds for what is stated from migration 113 on. Before it, a second statement of a relation was not recorded, so forgetting the first memory of such a pair still retires the relation. A relation retired that way, or lost before the change, returns the next time it is stated.
- A Core from before migration 113 cannot write relations to an upgraded database. The migration file names the rollback; the built-in updater restores its backup.
- Two `add_relation` calls at the same moment can leave two rows for one relation. This is harmless.

## Revisit conditions

- Graph edges that the old behaviour left behind show up in practice. Only the pruning of merged, split or marked entries removes them, in the default graph bank and not for `RELATES_TO`.
- A failed graph delete, which is logged and not retried, or a database error between the graph delete and the second look, shows up in practice.
- Recall's graph search needs an order or a limit.

## Status history

- 2026-12-23: Finalised by verification, after an independent code and security review.
