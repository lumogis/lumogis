# ADR-413: Un-sharing takes the text out of search first, and the row goes last

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning and plan review (claude-opus-5-6), with reviews by claude-sonnet-5-6 and gpt-6.3-astra
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1169
**Amends:** ADR 155 (order of an un-share, who takes the document lock) and ADR 285 (what Data check lists)

## Context

A shared item is a copy: a row with `scope = 'shared'` in Postgres and points with the same source id in Qdrant. For documents, notes, chats and voice memos, search and chat answer straight from the points.

An un-share deleted the row first and the points after. When the search index was down in between, a document's retry found no row and reported success; for notes, chats and memos the failed delete was only logged. The person saw "not shared" while the household still found the text, nothing recorded that work was left, and Data check did not notice it for documents. Un-sharing from the shared items page and by an admin also ran without the lock that sharing takes, so a share still running could write text after the removal. Only the family folder (ADR 379) already did it in the right order.

## Decision

1. **Text first, counted, then the row.** `projection.unproject_*` deletes the points, counts them, and deletes the row only when none is left. Otherwise it raises `UnshareIncomplete`. While text is left, the item is shown as shared and can be un-shared again. For a deleted member's kept item whose points may still name the old source id (listed in `member_erasures.kept_items`), one filter deletes and counts both ids. A collection that does not exist counts as empty. An admin's un-share that names such an item by its old source id, with no shared row under that id, deletes nothing while that listing is pending and answers 409 `shared_item_changed`: the item is now the last copy, and the admin's list still says the owner keeps their original.
2. **Only where search answers from the points** (`documents`, `conversations`). Entries and signals keep "row first": every reader of an entry checks the row, so the row is what hides it, and it must go even when search is down.
3. **Every un-share of a document holds the document lock**, and fails when it cannot get it. Handing over a deleted member's document locks the old and the new one.
4. **A late share never undoes a newer un-share.** Under the lock, a share job stops when a newer un-share job exists for the document. An un-share made at once queues such a job while a share is in flight. An un-share job always runs: in doubt, something ends private. An admin's un-share queues it only after the audit record is written, so a removal that could not be recorded does not happen later.
5. **A document's points are picked by source id and owner.** An import gives documents new ids and keeps the old source ids, so the id alone can name another member's text.
6. **Data check lists text that is still shared by mistake**, one line per document, as `vectors_orphaned` with `shared_copy`. A copy counts as live when a shared row matches its owner and path or its source id, so text that is still shared is never offered. **Remove** looks again under the lock, then deletes all of that document's shared text and nothing else. A re-check counts all of that document's shared chunks, so a removal that stopped half way stays listed.

## Alternatives Considered

- A table of removals that are still to be done, with a sweep: a second record of the same fact. The row already is that record.
- The strict order for entries too: a search outage would keep an entry visible that no longer belongs to a shared document, and that path has no retry.
- Letting Data check remove leftovers by itself: its rule is that nothing changes until an admin confirms.
- Newest wish wins in both directions: a repeated un-share can reuse an older waiting job, which would then stand down and leave the document shared.
- A lock for notes, chats and memos: they are shared within one request by the person who also un-shares them.

## Consequences

- Easier: one order for all callers; the family folder's own version is gone. A graph event that fires when the row is gone now also means that the text is gone.
- Harder: while search is down, nothing can be un-shared. The person is told so on the shared items page, in the chat and in the admin list. The Library tries three times over about six minutes and then shows "Shared" again, without a message.
- An un-share waits for a running share of the same document.
- A note refreshed in the very moment of an un-share, with search failing at the same moment, can leave one point. Data check lists it.
- Rows and points of an imported account still carry the source ids of the old installation.

## Revisit conditions

- Another kind of shared item is searched by its text: it belongs under decision 1.
- Members un-share during outages often enough that the Library needs its own message.

## Status history

- 2026-12-25: Decided in planning; revised in plan review (only the share job stands down, owner in the filter, both documents locked)
- 2026-12-25: Finalised by verification — implementation confirmed the decision; the build added the source id to Data check's grouping and removal
- 2026-12-25: Amended after ChatGPT's code review (decisions 1, 4 and 6): a deleted member's items by both source ids, a missing collection counts as empty, an admin's un-share queues after its audit record, Data check counts all shared chunks again
- 2026-12-25: Decision 1 extended: an admin's un-share by a kept item's old source id deletes nothing and says the list is out of date, instead of clearing its points as an orphan, because the kept item is the last copy
