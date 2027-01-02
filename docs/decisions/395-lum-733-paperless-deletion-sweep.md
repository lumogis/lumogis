# ADR-395: Documents deleted in Paperless are removed, and absence alone is not proof

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-26
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-733
**Amends:** none

## Context
Lumogis only asked Paperless for newer documents. A document deleted there stayed in the Library and in search for good.

## Decision
After each successful poll Lumogis asks Paperless about the documents it already holds. Paperless is only ever read.

- An unclear answer (unreachable, refused, redirected, unexpected) ends the check and removes nothing. A document counts as gone only when Paperless answers 404 for that document.
- A document in the Paperless trash is removed at once.
- A document gone without being in the trash is marked, and removed only when it is still gone a day later, Paperless still shows other documents of that source, and no more than five documents of the whole source are missing that way. Otherwise it is kept and Activity names it. When more than five go at once, or Paperless shows none of the documents, all of them are recorded as kept: they are never removed on absence alone, and they no longer count against later removals.
- Removal takes the same path as Delete in the Library, and Activity names what was removed. These Activity rows name documents, so an admin reading another member's Activity does not see them.
- Lumogis remembers which documents this check removed. When Paperless lists one again (restored from its trash), it is taken in again and Activity names it. A document the member deleted in Lumogis never returns this way.

## Alternatives considered
- **Treating "not in the list" as deleted:** not chosen; a changed permission or a restored server looks the same.
- **Counting missing documents per run:** tried and dropped; a run sees only a part, so the next run removed the remainder.
- **Removing a few missing documents without trash evidence at once:** tried and dropped; it could empty a very small library.

## Consequences
**Easier:** a deletion in Paperless also holds in Lumogis.
**Harder:** larger clean-ups in an emptied trash are kept and must be deleted in the Library.
**Future work must know:** the ledger row of a removed document stays, with `purged_at` and `removed_upstream_at` set. Only rows with both are read again.

## Revisit conditions
- Documents are kept too often in practice, for example because the key cannot read the trash.
- Another external source needs the same rules.

## Tracker linkage
- LUM-733.

## Testing retrospective
- Unit tests against a mock server and a live lane against a real Paperless 3.0.4 with Postgres and Qdrant.

## Status history
- 2026-12-23: Finalised by retrospective, after the code was merged. There was no written plan.
- 2026-12-23: Amended. A document restored in Paperless now comes back at a later check (migration 118); before, it never did. Documents removed before this change do not come back.
- 2026-12-23: Amended. Kept documents are named in Activity and recorded (`held_at`), so that an earlier large loss no longer blocks every later single removal. The limit of five still applies to each new loss, counted over every document not yet kept.
- 2026-12-23: Amended. A delete in Lumogis now always wins: it clears `removed_upstream_at`, also on a row the poll had already re-read, and a check that is running looks at the ledger again before it removes or restores a document.
- 2026-12-23: Amended. The Paperless Activity rows are hidden from an admin reading another member.
- 2026-12-26: Amended. When Paperless shows none of the documents, all of them are recorded as kept (`held_at`), as when more than five go at once. Before, the day of waiting ran on meanwhile, so when one came back, up to five others were removed.

## Amendments

* **2026-12-23:** Nothing is checked while the address saved with the Paperless key differs from the source's address.
