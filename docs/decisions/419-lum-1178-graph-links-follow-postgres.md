# ADR-419: Links in the graph follow Postgres

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning (claude-opus-5-6); revised in plan review
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)

**Builds on:** [ADR 412](412-lum-969-graph-forgets-deleted-items.md) (the graph forgets deleted items), [ADR 259](259-lum-952-graph-reconcile-correctness.md) (graph reconcile correctness; this record changes its point 2)

**Linear:** LUM-1178

## Context

Two entries named in the same sources get a link with a count. The count was only ever raised, on purpose (ADR 259), and an admin's recount left a link alone when no shared source was left. After deleting the documents that named two people together, chat kept getting "A relates to: B (3)" as long as both were named somewhere else. The household's copies of such links were never recounted. Relations from a memory that an AI tool was told to forget stayed too, because Core cannot reach the graph in the mode the standard image supports.

## Decision

Postgres is the authority for these links, as it is for entries (ADR 259) and items (ADR 412). The daily reconcile makes the graph match:

- Every counted link gets the number of sources both entries share now. A link without a shared source is removed. The household's copies are only lowered or removed, never raised: the owner's number includes private sources, and other members can see the copy.
- A relation an AI tool stated is removed when no active row states it any more. Such a relation carries no count; where it shares its place with a counted link, only the count goes.
- When a new source arrives while the pass runs, the pass sees it in a second read and puts the link back.
- The two directions of "relates to" count as one relation: it goes only when nothing active states it in either direction.
- FalkorDB returns at most 10,000 rows per query as shipped, without an error. Every pass that compares the whole graph with Postgres therefore reads it in pages, also the older cleanups of entries and items and the move to the first account.
- Links of entries that Postgres does not know are left to the orphan cleanup, which has guards against an empty or wrong database. While an old install is still being moved to its first account, the pass waits, and rows that have not moved yet count.
- Writing a new source still only raises a count (ADR 259), because several workers write at once. `POST /kg/recount-cooccurrence` runs the same comparison on request, with a preview by default.

## Alternatives Considered

- **Correct the links at the moment of a delete:** every path that deletes something would have to send the entries it touched, and the daily comparison would still be needed for lost events. What remains for up to a day is a number and two names that are both still in Lumogis.
- **Mark the graph's links with their sources:** rejected in ADR 259 already; it grows without bound.
- **Use the "is in the graph" stamp of archived relations:** the stamp is cleared for other reasons too, so leftovers would stay for good.

## Consequences

- Up to a day after a delete, a link or count can still be too high.
- Existing graphs are corrected in the first daily run, without anybody doing something. Counts that merges had inflated go down too, so a few links can fall below the threshold for chat.
- With the feature for facts that end over time switched on, a stated relation that was contradicted leaves the graph as well. Its history stays in Postgres.
- A copy's number stays as it was when the entries were shared, or lower.
- A forgotten relation that a merge moved to another entry before the pass ran has no row any more and can stay until that entry is rebuilt.
- Forgetting a memory takes out the relation it stated. That two entries were named in it still counts, because forgetting can be undone. A deleted chat no longer counts: its links go with it (ADR 412).
- New code that writes counted links must take the count from Postgres.

## Revisit conditions

- The daily pass takes minutes on a real graph.

## Status history

- 2026-12-25: Draft created with the plan
- 2026-12-25: Revised during plan review, round 1 — the household's copies are never raised
- 2026-12-25: Revised after the code review: scans in pages, one relation for both directions, copies without a count are looked at too
- 2026-12-25: Finalised by verification: implementation confirmed the decision
- 2026-12-25: Amended: a deleted chat's share of a count goes too (ADR 412)
