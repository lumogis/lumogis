# ADR-341: Unsharing an entry removes its shared graph node at once

**Status:** Finalised
**Created:** 2026-12-14
**Last updated:** 2026-12-14
**Decided by:** exploration (claude-opus-5-5); revised in plan review (rounds 1 and 2)
**Finalised by:** verification 2026-12-14 (claude-opus-5-5)

**Builds on:** [ADR 158](158-graph-aware-entity-sharing-lum586.md) (graph-aware entity sharing), [ADR 259](259-lum-952-graph-reconcile-correctness.md) (orphan cleanup), [ADR 269](269-lum-967-entity-kind-correction.md) (the stored row is the authority for kind and name), [ADR 272](272-lum-966-entity-delete-wont-learn.md) (entry delete: an after-commit event), [ADR 308](308-lum-1023-entity-refresh-reshare-race.md) (refresh: write, then re-check the row)

**Linear:** LUM-1083

**See also:** [ADR 412](412-lum-969-graph-forgets-deleted-items.md) does the same for the nodes of deleted and unshared documents, chats, notes and audio memos.

## Context

When a member shares a document, its extracted entries get a household copy: a Postgres row, a Qdrant point and, through the `DOCUMENT_SHARED` webhook, a shared `:Entity` node with shared `RELATES_TO` edges. Unshare deleted the row and the point but nothing in the graph. The shared node stayed until the daily orphan cleanup at 03:00, so other members' chat graph context, `/graph/ego`, the `query_graph` ego answer and `/graph/path` kept naming the entry for up to a day. A `DOCUMENT_SHARED` still queued at unshare time re-created the node, because the share handler wrote the event's name without reading the row, and its unguarded stamp could hide a renamed row from the reconcile. The webhook has no retry, and both Core and the graph service process events on several threads, so a share and an unshare for the same entry can run in either order. The same exposure exists in `GRAPH_MODE=inprocess`, where shared nodes come from the daily reconcile.

## Decision

The shared row in Postgres is the authority, and the shared graph node follows it from both sides. One graph-writer step, run under the per-entity projection lock, makes the node match the row. With no row it deletes the node and its edges. With a row it writes the row's name, kind and source, then re-checks the row and deletes what it wrote if the row has gone. It stamps the row only while the name, kind and source it wrote are still current. The `DOCUMENT_SHARED` handler and the daily shared reconcile use this step.

A new `ENTITY_UNSHARED` event (ids only) is fired after the shared row is deleted and committed: entry unshare, document unshare, admin unshare, the re-ingest retraction and the purge of a shared document. Removing a shared row inside an open transaction is refused with an error, so the event always follows the commit. That event, and the orphan cleanup, use the step's remove-only form: they re-read the row under the same lock, delete the node when the row has gone, and never write a node. The event is registered as a webhook and in-process, so both graph modes tear down, while shared-node writes stay service-mode only as ADR 158 decided.

The graph service (and Core in in-process mode) runs the shared-node part of the orphan cleanup a minute after start-up and then every hour, to cover a teardown lost while the graph service was down or a webhook lost while it was up. A run that has to remove a node logs a warning, because that usually means an unshare event was lost. The daily orphan cleanup stays as the final backstop, and keeps its plain delete for older shared nodes that carry no scope, which the row check cannot match.

## Alternatives Considered

- **Fix only the share handler:** a node created by an on-time share would still stay after an unshare until 03:00.
- **Re-check neighbours against Postgres in each graph reader:** it fixes each reader separately, covers paths only partly, leaves the node in place, and every future reader would have to remember the filter.
- **Run the shared-node cleanup every few minutes instead of an event:** a permanent poll for a rare action, and still not immediate. An hourly run as a backstop behind the event is kept: it is cheap and bounds a lost event to about an hour.
- **A durable unshare record with a retry sweep (the shape of the entry-delete design):** a migration and a sweep for a failure that the hourly pass already bounds to about an hour.
- **Let the unshare event write the node when the row is back:** it would give in-process mode a shared-node writer, which ADR 158 rules out, and the share event already writes it.
- **Reuse the entry-delete event:** it removes the member's own node too, and its record would block a later re-share.

## Consequences

- **Easier:** an unshare takes the entry out of every graph answer at once, in both graph modes, for every current and future graph reader. Share and unshare events can arrive in any order and in any number, and the result still matches Postgres.
- **Harder:** every path that deletes a shared entry row must fire `ENTITY_UNSHARED` after its commit. The event contract gains one member, a change to four coordinated files plus the contract test.
- **What the share event carries:** the share event's name and kind are now advisory. The graph writes the stored row's values.
- **Residual:** an unshare whose event is lost (a failed webhook, or Core killed before delivery) leaves the name visible until the next hourly cleanup. A merge that drops a shared copy fires no event either; the hourly cleanup removes that node too.
- **Unchanged:** for the moment between a late write and its re-check, the node can still add one to another member's graph node count (an accepted class, as with notes and sessions). Interior nodes of a path are still not scope-checked (an existing, documented limitation).
- **What future work must know:** future derived copies of shared items (notes, audio memos, sessions, an entry split) should use the same make-it-match-the-row step, not a write-only handler.

## Revisit conditions

- Logs or reports show unshare teardowns lost while the graph service was up, for example from repeated webhook POST failures, and an hour is too long. Then add a durable unshare record with a retry sweep.
- The graph service runs more than one process, or events are delivered from more than one queue consumer process. The per-entity lock is per process, so re-check whether the write-then-re-check order alone still holds.
- A graph reader is added that serves shared nodes without going through FalkorDB's current state, for example a cache. It must then confirm rows itself.
- Hidden entries named as neighbours become a member-facing problem. The reader filter considered here is then the right tool, together with the item already recorded for the graph map.

## Status history

- 2026-12-14: Draft created in exploration
- 2026-12-14: Revised during plan review, round 1 — the unshare event and the orphan cleanup only remove a node (they re-read the row and never write), keeping shared-node writes service-mode only (ADR 158); the shared-node cleanup runs hourly after a first run a minute after start-up, so a lost event is bounded to about an hour.
- 2026-12-14: Revised during plan review, round 2 — clarification only: older shared nodes without a scope keep the daily cleanup's plain delete (the hourly pass leaves them alone), and an hourly run that removes a node logs a warning. No decision changed.
- 2026-12-14: Finalised by verification — implementation confirmed the decision. Implementation deviated in one detail: the write step also checks that the row's source (`published_from`) is unchanged, at the re-check and in the stamp's guard, because a merge can re-point a shared row while its node is being written; such a row is left stale for the reconcile.
