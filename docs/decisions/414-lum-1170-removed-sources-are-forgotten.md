# ADR-414: Removing a source deletes its documents like the Library does, and a deletion always finishes

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning and plan review (claude-opus-5-6), with critiques by claude-sonnet-5-6 and gpt-6.3-astra
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1170
**Extends:** ADR 103 (retry of a partial document purge), ADR 104 (the sweep for chats)

## Context

Removing a mailbox or Paperless took its documents out of the Library and the search index with code of its own. That code did not know the entries (people, places, things) learned from a document, so chat went on recalling them. When the search index was down, the record that names the documents was deleted all the same, and their text stayed findable with nothing left to find it by. An ordinary document deletion leaves a tombstone in that case, but only a second press on Delete continued it.

## Decision

1. **One way to delete a document.** Removing a source runs `purge_document` for every document of that source. There is no second, smaller deletion.
2. **The database part is never put off; the search and graph part may be.** When a store does not answer, or a large archive takes longer than 20 seconds, the remaining documents get their database part and a tombstone at once.
3. **A sweep finishes every open tombstone**, every five minutes, oldest and least tried first, without giving up. It never deletes a file, and it skips a document that is live again.
4. **What a removed source left behind goes too.** The sweep looks for links to documents of a source that no longer exists, and in the search index itself for points of such documents (after each start and after each removal, again until a look finds nothing). A document whose source is gone, whose member exists, that has no Library row and no tombstone still due to delete its points is deleted in the same way. This covers removals by older versions, a read that stops halfway and a removal that failed partway. A document with a Library row of its own is not one of them: if its deletion failed, it stays listed, for the member to delete.
5. **A merge's undo shares nothing that is no longer shared.** A household copy comes back only while the surviving entry still has one, and a copy that exists because of a document needs a shared document that names the entry.
6. **A kept entry given to a new owner keeps its links under the old document's owner id** until the document itself is given away or deleted. The erasure sweep leaves links alone that lead to another member's entry. When the document is given on, the entry goes with it only if it still has a household copy, and then only that copy's name and kind. When the new owner merges the entry, the links move with it, and the undo moves them back.
7. **Whoever writes a document of a source looks for the source afterwards** and deletes what it wrote if the source is gone. The removal looks for documents after it deleted the source, so one of the two always sees the other. An entry's search point is checked too: whoever writes it looks for the entry afterwards and removes that entry's points if it is gone. A read also looks before it writes the point, because the point id comes from the name and may by then belong to a new entry, and it announces nothing to the graph for an entry that is gone. The check of an entry's search point holds for reading a document, note or chat and for renaming, not for giving a kept entry to a new owner or for household copies; readers confirm hits against the database.
8. **The names of a deleted document go too.** The sweep also deletes links of a path that has a deletion record and no living document (Library row, Paperless or mail record), for members who still exist. An entry goes with them only if nothing else holds it: no other mention, no household copy its owner shared, no relation, and nobody has renamed, merged, split or re-typed it. That is stricter than an ordinary deletion, because a leftover may be old and worked on since. The deletion record is required: a file that was partly blocked has text and names without a Library row on purpose.
9. **After an import the search index is looked at again,** because an archive can carry text of a source that was removed.

## Alternatives Considered

- Teaching the old source clean-up about entries: a second copy of the rules for orphans, household copies, chat attachments and retries.
- Refusing to remove a source while the search index is down: the member could not remove a mailbox during an outage, and the tombstone already carries the work.
- Giving up after 20 attempts, as the sweep for chats does: an outage of two hours would leave text findable for good.
- A record of every document before its first search point is written: for an attachment that is a Library row, which would show a failure while the file is still being filed.
- Leaving such points to the Data check: it waits for an admin, and it leaves external documents out.
- Moving the links of a kept entry to the new owner's id: the kept document still belongs to the old id, and giving that document away later would no longer find the link.

## Consequences

- Removing a source with many documents takes longer, by about the time of deleting them in the Library; the search part is cut off after 20 seconds and finished by the sweep, about 1,000 documents every five minutes.
- An entry that other mail, notes or documents also name stays. So do the mail rows themselves; that is a choice made earlier.
- After an undone merge a search point that cannot be deleted after three tries stays until the entry is shared or deleted again; the undo has no tombstone.
- Text of a removed source that no record names can be found until the next pass of the sweep, normally at most five minutes and longer while a store does not answer.
- A look reads the owner and path of every document point once; 100,000 points take about two seconds.
- After an older database is restored beside a newer search index, the text of sources added since is removed, as nothing can list it any more.
- After an undone merge the household can see less than before the merge, never more. The member can share the entry again.
- A file that is deleted, dropped in again and then partly blocked keeps its text and loses its names; so does a Paperless document that is restored and partly blocked.
- An entry that stays only because somebody edited it has no mention any more; its owner can delete it.
- If the database fails in the same read in which the document is deleted, text written by that read can stay in the search index.

## Revisit conditions

- Archives of tens of thousands of documents are removed often: delete the search points in batches.

## Status history

- 2026-12-25: Decided in planning
- 2026-12-25: Revised during plan review, round 1: documents that are being read in during the removal, and the details of an entry that was given away
- 2026-12-25: Finalised by verification: the reviews of the code added the household copy as the only source of a given entry's name, and a new tombstone for a document that a restore had brought back. A prune of the Library leaves documents without a file of their own alone.
- 2026-12-25: Amended after a further code review: the sweep looks at the search index for text of removed sources (point 4), and an entry's search point is checked after it is written (point 7).
- 2026-12-25: Amended after a further code review: names of documents that were deleted while they were read (point 8), and the look after an import (point 9)
