# ADR-379: The family folder is a mirrored household source (LUM-891)

**Status:** Finalised
**Created:** 2026-12-22
**Last updated:** 2026-12-23
**Decided by:** plan and two review rounds (LUM-891); design agreed in LUM-890
**Finalised by:** verification 2026-12-22 (claude-opus-5-6)
**Relates:** [ADR 230](230-lum-884-ingest-and-chat-tool-ownership.md) (library folders come from configuration only), [ADR 285](285-lum-970-mount-check-integrity-report.md) (Data check)

## Context

Library folders were indexed as one person's private documents, set by a hidden variable. The watcher saw only new files, and nothing was ever removed. A household expects one folder everyone can ask about.

## Decision

1. An admin names one family folder in Core. Until then nothing changes.
2. Its documents stay rows of one owner and are shared by the existing projection. The shared row records that the folder shared it, and whether that finished.
3. One mirror job compares the folder with the index: it adds, re-reads, shares, unshares and removes. Events and polling only ask for a run.
4. Leaving Family is immediate and fails closed. Joining happens in the job, under a lock that re-reads the setting.
5. Suspicious mass removals leave Family but are kept for the owner until an admin confirms.
6. "Only me" subfolders belong to the admin who marked them. If such a folder is missing, new and changed files in every library folder wait until an admin says where it went. A new folder at the old name does not count: the marked folder is known by its inode number, or by its files on mounts that number folders anew. The marks and the setting outlive the accounts they name, so deleting an admin never publishes their folder.
7. The folder is not in the Lumogis backup.
8. The family folder must lie in a library folder. The same disk mounted under a second path would otherwise show "only me" folders under names nobody marked.
9. People and other entries that documents share carry their other names and tags into Family only when everything known about them comes from shared documents. Otherwise Family sees the name and type. Entries shared by hand stay as they were shared.

## Alternatives considered

- A household-owned row: every visibility rule and foreign key assumes a person.
- Acting on each file event: events are lost on network mounts and arrive in any order.
- Extending the existing folder scan: it would change installs that have not decided.
- Following a renamed "only me" folder by its contents: files not indexed yet have nothing to match, and would be published.
- Deleting at once on a mass removal: an unplugged disk would empty the library.

## Consequences

- Easier: one place answers where a path belongs.
- Harder: a rename gives a document a new id, so old answers, project file lists and chat attachments lose it.
- Harder: deleting an "only me" folder pauses new sharing until its mark is dropped.
- Anything that shares or removes a library document must ask `placement_for` first.
- Going back to an older image leaves the copies the folder made shared; switch to private first.
- Deleting the account that owns the library stops the mirror until an admin saves again.

## Revisit conditions

- A second shared space.
- Households with folders too large to list every 15 minutes.

## Tracker linkage

LUM-891. Settings page: LUM-893. Deleting a member: LUM-188. More shared spaces: LUM-932.

## Status history

- 2026-12-22: Finalised by verification.
- 2026-12-23: Points 6, 8 and 9 made precise after independent reviews.
- 2026-12-23: Amended by verification of LUM-1150 (claude-opus-5-6), see Amendments.

## Amendments

* **2026-12-23:** Only the account that marked an "only me" folder, or an admin once that account is deleted, can drop the mark. The mark of an admin who was made a member stays until they are admin again or the folder is renamed back.
* **2026-12-23 (LUM-1150):** A family folder on a disk that is not connected keeps its documents, in Family and in the index. A run remembers the inode number of the family folder when it reads files there. When no readable file is in the folder, and it cannot be listed or has another number, it counts as "away": nothing in it is removed, not even after a confirmation, and an admin is told. An emptied folder keeps its number, so really deleted files still leave Family, the last one included. This holds in both modes. Rejected: waiting for a confirmation whenever the folder is empty (a deleted last file would stay in Family); the device number (it changes with every mount); a marker file (library folders can be read-only); finding a renamed family folder by its number (the top folders of many disks share one). Consequence: renaming or deleting the family folder itself takes nothing out of Family until an admin chooses a folder or turns Family off.
