# ADR-412: The graph forgets deleted and unshared items

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning (claude-opus-5-6); revised in plan review
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)

**Builds on:** [ADR 341](341-lum-1083-shared-entity-unshare-graph-teardown.md) (an unshared entry leaves the graph at once), [ADR 259](259-lum-952-graph-reconcile-correctness.md) (orphan cleanup, entries only), [ADR 390](390-lum-188-member-erasure.md) (deleting a member)

**Linear:** LUM-969

## Context

The graph holds a node for each document, chat, note and audio memo, next to the nodes for people and things. In the graph mode the standard image supports, Core has no graph connection of its own. The graph step of a delete therefore reported success without doing anything, and the hourly and daily cleanups leave these nodes out on purpose (ADR 259), because they have no row in the entries table. The file path of a deleted document and the summary and topics of a deleted chat stayed in the graph and in its later backups. Unsharing a note, memo or chat left the household's node too. A summary job that was running while its chat was deleted sent the summary to the graph afterwards.

## Decision

Postgres is the authority for these nodes as it already is for entries: a node whose row is gone is removed.

- After a delete or an unshare has committed, Core sends one event, `EVIDENCE_REMOVED`, with ids only. The graph looks up the item's own node and its household copies, reads their rows, and deletes the nodes that have none. It never writes, and a node whose row exists is kept, so a late, repeated or forged event cannot remove a live item.
- After writing a chat's node, the graph reads the chat's row and removes the node again if the row is gone, so the order of the two events does not matter.
- The hourly cleanup also looks at these four kinds of node. It deletes a node only when two passes in a row found no row for it, because a chat's node can exist for a moment before its row is saved. A document from Paperless or a mailbox counts as existing as long as its own record does, also when it is not in Library. The cleanup removes nodes that older versions left behind, about an hour after the graph service starts, and covers lost events and every path that sends none.
- It refuses to delete anything when the database has no accounts (a wrong or empty database). There is no limit on the number of deletions: a limit would keep exactly the installs with the most leftovers from being cleaned.
- A summary job stops when its chat has been deleted, and removes what it saved if the delete came while it was saving, also when saving failed half-way. A delete always removes the member's own summary row as its last step, because the first summary may be saved while the delete runs.
- A delete is one database transaction and then the other stores. If the transaction fails, nothing is deleted, and the chat or document route answers 503, as the notes route does. `partial` in the result is true while any part is not done, the database part included, so "not partial" means finished. A summary job for a deleted chat runs again while any part of its clean-up is left.
- In service mode Core always leaves the graph to the graph service, also when `GRAPH_BACKEND` is set in `.env`: the standard Core image has no graph writer.

- A document deleted while it is still being read leaves nothing either (added after a further code review). Its names are stored after the document, seconds to minutes later, so every read looks at its end whether its document still exists, and deletes what it wrote if not. A re-read updates the row it started from and never makes a new one, also when its job waited or is run a second time. How leftovers of older versions go is in [ADR 414](414-lum-1170-removed-sources-are-forgotten.md).
- **Deleting a chat means "forget this"** (decided by the product owner on 2026-12-25; before, the people and things found in a chat stayed). Entries that only the deleted chat named go with it. An entry stays, and loses only this link, when another document, chat, note or memory names it, when its owner shared it, when it has a stated relation, when somebody edited, merged or split it, or when somebody chose Keep for it in the review queue. This runs right after the delete; if it can't finish, the delete answers `partial` and the five-minute sweep completes it. The same sweep does it for chats deleted earlier, which it knows from their deletion records.
- A chat made with "Fork from here" starts as already summarised, so the names of the copied part hang on the original. When the original is deleted, its copies are marked to be summarised again and keep their names. Copies whose original was deleted before this change are recognised by messages older than the chat itself.
- Finished background jobs that still hold a deleted chat's text (from `POST /session/end` and `POST /entities/extract`) are deleted too, and so is a waiting extraction job.

## Alternatives Considered

- **A call that waits for the graph's answer, as for deleting a member:** a delete would report "partly done" whenever the graph is down, and it needs its own retry. The cleanup already gives the same end state.
- **Only the hourly cleanup:** simplest, but a deleted chat's summary would stay readable to its owner for up to two hours.
- **Extend the entry cleanup to these labels:** its live set is the entries table, and its guard and merge handling do not fit; ADR 259 forbids it for that reason.
- **Use the deletion records (`purged_documents`, `purged_conversations`) instead of the rows:** they do not exist for notes or unsharing.

## Consequences

- A deleted document, chat or note and an unshared note, memo or chat leave the graph at once in both graph modes. Since ADR 414 that includes the documents of a removed mailbox or Paperless source. Undoing a filed attachment and pruning missing files send no event, so their nodes go with the hourly cleanup, within about two hours. Existing graphs are cleaned without anybody doing something.
- An event lost while the graph is down leaves the node until the cleanup has run twice, within about two hours of the graph running again.
- A new kind of node that stands for an item needs a line in the list of tables, or nothing cleans it up.
- Backups made before the cleanup still contain the old nodes until they are rotated out. After restoring one, the cleanup removes them again.
- A spelling, tag or second name that a deleted chat added to an entry which stays is kept: nothing records where it came from.
- After an original is deleted, its copies are summarised again once, on the local model.
- Accepted: when signing in is first set up on an old install and moving the notes fails half-way, the hourly cleanup can remove a learned note's node. The note stays, and learning it again restores the node.
- Accepted: a summary saved in the millisecond between a delete's last statement and its commit stays.

## Revisit conditions

- The graph service runs as more than one process: the "seen twice" list is kept in memory per process.
- Items get nodes without a Postgres row on purpose.

## Status history

- 2026-12-25: Draft created with the plan
- 2026-12-25: Revised during plan review, round 1 — records of Paperless and email documents count as existing; clearer about which removals wait for the cleanup
- 2026-12-25: Revised during implementation: the delete removes a summary saved meanwhile, and service mode decides who writes the graph
- 2026-12-25: Finalised by verification: implementation confirmed the decision
- 2026-12-25: Amended after a second reading of the finished code: a delete whose database part failed answered "deleted" for a chat, and looked like it for a document
- 2026-12-25: Amended after a further code review: a document deleted while it is being read
- 2026-12-25: Amended: deleting a chat also removes what was learned only from it
