# ADR-432: Files that gave no document are listed for their owner

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** the owner (the list and the reasons only); details in planning and plan review (claude-opus-5-6), with two reviews by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1158, LUM-1194 (point 1)
**Follows:** ADR 379 and ADR 424, whose revisit condition ("then the skipped files belong on a screen") is met

## Context

A file that was too large, had no text, was held back by the check for hidden instructions or could not be read was only named in the log. A member's upload disappeared after the upload panel closed, and its file stayed on the disk with nothing pointing at it.

## Decision

1. **One small table, `unread_files`** (migration 131), one row per account and file, written where a read ends.
2. **It is a note, not a decision.** Nothing asks it whether to read a file. A wrong or missing row never keeps a file out.
3. **Each row is checked when it is shown**: the file is there, still belongs to this account and has no document. An unplugged disk hides rows, it doesn't delete them.
4. **Everybody sees only their own.** Library files go to the library's owner, files in an "only me" folder to that admin, inbox files to the inbox owner.
5. **Four reasons:** too large, no text, held back, could not be read. The last makes no guess, because a damaged file and a service that was away can't be told apart for certain.
6. **A file that a chat uses is never listed**, so it can't be deleted there. Files sent in a chat are filed by the same job as uploads.
7. **A picture without text in a library folder or the inbox is no entry.** That is what most photos are. The same picture as an own upload is one.
8. **A member can delete own uploads from the list**, nothing else. Files in library folders and the inbox are never touched.

## Alternatives Considered

- Reading the log, or the memory of the two sweeps: neither survives a restart, and they know no uploads.
- Library rows without a document: every reader of documents would have to leave them out.
- Listing every kind of file Lumogis can't read: a folder of videos would fill the list.

## Consequences

- Easier: "Where did my file go?" has an answer on a screen.
- Not listed on purpose: a file whose job was cut off by a crash, and library files that fail before the family folder is decided.
- When a folder becomes another admin's "only me" folder, that admin sees its unread files after the next read.
- The table is not part of an account export. It can be made again by reading.

## Revisit conditions

- Files that are read only in part should be shown too.
- The hidden-instruction check in its strictest setting leaves text of partly held back files in the search.

## Status history

- 2026-12-25: Decided in planning; revised in two plan reviews (chat files, neutral reason, pictures, deletion in one step)
- 2026-12-25: Finalised by verification. The code review put own uploads first and removed a reason that could be false
