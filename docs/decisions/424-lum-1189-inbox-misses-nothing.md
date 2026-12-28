# ADR-424: A regular look finds the inbox files, events only make it faster

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning and plan review (claude-opus-5-6), with a review by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1189
**Amends:** ADR 070 (how inbox files are found, what the poll compares, when a file goes to quarantine) and ADR 290 (which library scans run in slices)

## Context

In the default mode the inbox read a file only when a file event came. A copy that took longer than 1.5 seconds was logged and never read. The same happened to files that arrived while Lumogis was off and to files saved again in place. While Postgres, Qdrant or Ollama was away, a new file was moved to quarantine, because only a few network errors counted as temporary. Poll mode compared the file's time with the time of the Library row, so it missed changes made during a read, read files without text again every ten seconds, and brought deleted documents back. A shared file that was replaced lost its text for the household.

The family folder (ADR 379) had already solved most of this with a sweep that compares time and size.

## Decision

1. **A look finds the files; events only make it faster.** The job `inbox_poll` runs at start and then every two minutes in `event` mode, and at the configured interval in `poll` mode. It walks the inbox with its subfolders. A file event reads one file sooner, by the same rules and under the same lock.
2. **"Read" means read in this state.** The file's time and size from before the read are stored on its Library row (`source_mtime_ns`, `source_size`) once everything is done, the household copy included. A file in any other state is read, also an older one. Files that give nothing are remembered in memory and read once more after a restart.
3. **Deleted stays deleted.** The record of a deletion keeps the file's time and size (migration 127), and a file in exactly that state is left alone. A record without a state (an older deletion, or a version that was not completely read) goes by time: a file older than the deletion is left alone. The stored state is emptied before a changed file is read, so a deletion in between can't leave a wrong one. The time and size are stored only if the file still has them after the read. A document deleted while its file waits or is being read stays deleted. A file that is created or moved in is read all the same.
4. **No second owner.** A file that another account already has as a document is not read for a new inbox owner until it changes.
5. **Only the file itself can send a file to quarantine.** Errors of Postgres, Qdrant, Ollama or the disk never count, nor does a file that is still changing. The file moves after its third own failure in the same state, at least a minute after the first. In between the pauses grow from 2 to 60 minutes.
6. **A look reads nothing while a service is away** or the AI model is still downloading. It uses the same throttle as other bulk reads and ends after five minutes; the next one goes on.
7. **Library folders before the family folder is decided** also react when a file is closed after writing. Every library scan runs in slices, and a plain scan is not swallowed by a waiting continuation. A fault while a file is queued no longer ends the watcher; that file is found by the next start or Rescan.

## Alternatives Considered

- A longer wait for a stable file: it only moves the limit, and it does nothing for files that arrive while Lumogis is off.
- Letting the inbox use the family folder's sweep: that one also shares, moves and deletes documents after the files. The inbox must not delete a document because its file is gone.
- Comparing only the content hash: every look would read every file from the disk.
- Judging a deletion by time alone: a corrected file with an older time would never be read, and a clock that runs ahead would bring deleted documents back.
- A table for files without text: it saves one read per restart.

## Consequences

- Easier: one set of rules for both modes, start-up and events. Files missed by older versions are read after the update.
- Whoever empties the two stored values causes one more look at the file, never a second document.
- In `poll` mode, or while Lumogis is off, a deleted file that is put back with the same time and size is not noticed. Saving it again or uploading it helps.
- For a deletion without a stored state, a different file with an older time at the same path is not noticed either.
- A copy that pauses may first be read in part, and again when it is finished.
- Files that are too large or have no text are only named in the log.

## Revisit conditions

- Inboxes grow so large that a walk every two minutes is felt.
- People ask why a file in the inbox did not turn up in the Library: then the skipped files belong on a screen.

## Status history

- 2026-12-25: Decided in planning; revised in plan review (state kept with the deletion, errors of services never count, growing pauses, throttle)
- 2026-12-25: Finalised by verification. The code reviews added the emptied state before a read, the decision under the lock, and the second deletion after a read
- 2026-12-25: Amended after a further code review: a read never makes a new row for a document it knew, so the second deletion is gone; the library watcher survives a fault
