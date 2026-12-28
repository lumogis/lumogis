# ADR-390: Deleting a member erases their data everywhere, and what they shared stays without a name (LUM-188)

**Status:** Finalised
**Created:** 2026-12-22
**Last updated:** 2026-12-24
**Decided by:** Thomas (shared items, 2026-12-22); the rest by the implementation of LUM-188
**Relates:** [ADR 016](016-per-user-backup-export.md) (export), [ADR 243](243-lum-885-account-state-token-cascade.md) (what deleting an account revokes)
**Supersedes in part:** [ADR 017](017-mcp-token-user-map.md): revoked token rows are no longer kept after the account is deleted

## Context

`delete_user` removed the `users` row and revoked the member's access. Their documents, chats, mail, entries, search points, graph nodes and files stayed under an id that no longer had an owner. Only an admin could delete an account, and the export held the text of a member's documents but not the files.

## Decision

**One door.** `services/user_erasure.erase_member` deletes an account, whether an admin does it (`DELETE /api/v1/admin/users/{id}`) or the member (`POST /api/v1/me/delete-account`, with their password). Both answer with a receipt in the shape of the export manifest: one line per table, collection, graph and folder, with counts.

**Postgres first, the rest after.** Every row and the `users` row go in one transaction, which also writes a `member_erasures` row (migration 109). Qdrant, the graph and the files follow after the commit. A store that is down makes the receipt `partial`, and a job tries again every five minutes at first and later every six hours, until it succeeds. The job also repeats clean passes for the first hour, because a background job that was running at the moment of deletion can still write afterwards.

**The list of tables is the export's.** The tables come from `_USER_EXPORT_TABLES` and `_OMITTED_USER_TABLES`, whose completeness a test checks against the schema. A new per-user table is therefore erased without anyone having to remember it.

**What the member shared with the household stays, without their name.** Thomas: "keep them but let an admin have the option later to delete or potentially transfer ownership of documents". A shared item is a copy of a private one and used to disappear with it. Before the private rows go, each copy becomes its own source (`published_from` = its own id). It keeps the erased member's id, which no longer resolves to a name. The original file of a shared document stays on disk, so a new owner can get it. An admin deletes kept items on the **Shared with the household** page. An admin can also give one to another member (`services/kept_items.py`), at any time.

**Giving a kept item to a member** makes what they would have if they had created and shared it themselves: a private original and a household copy, both theirs. A document takes along its original file and the entries it names; an entry the new owner already has under that name takes the mention. The new copy is complete before the old one is deleted, so a transfer that fails half way loses nothing, and asking again finishes it. A shared project has no private original and only changes owner. Voice memos, chat summaries and mail or feed items cannot be given away: their originals are recordings, chats and accounts that went with the member. A document from a library folder cannot either: it follows the file there, and the next scan would read it again for the account that owns the folder.

**Refusals.** The last active admin cannot be deleted (400). Neither can the member named in `INBOX_OWNER_USER_ID` or `INGEST_PATHS_OWNER_USER_ID` (409), because the watched folders would go on filing documents under them. Once an admin has decided about the family folder (LUM-891), `INGEST_PATHS_OWNER_USER_ID` no longer blocks: the family folder setting names the owner from then on, its check stops when that account is gone, and the next admin who saves the setting takes over.

**Household speakers.** A pending request at a Home Assistant speaker stops naming the member (`forget_member`). The speakers themselves and their tokens belong to the household and stay.

**The audit event** (`__user_erasure__.completed` or `.partial`) is written for the acting admin, or for every admin when the member did it. It holds ids and counts, no names.

**The export** gains the original files (`documents/files/`) and a `README.txt`. A file that is missing or does not fit under the size limit never fails the export: the manifest and the README name it with the reason.

## Alternatives considered

* **Delete shared items with the account:** proposed first; rejected by Thomas. The household would lose documents it uses.
* **Move shared items to an admin at once:** rejected; it would put them in that admin's private lists without being asked for.
* **`ON DELETE CASCADE` from `users` on every table:** rejected. It says nothing about the other stores, gives no counts, and would delete the shared copies.
* **Delete the other stores first:** rejected. If the database step then failed, a member would still exist with their data gone.

## Consequences

* These stay: opaque ids in records of the household or of other people (invites, `created_by`, an admin's own Activity rows), files in the household's watched folders, and backups made before the deletion until they are replaced. Restoring such a backup brings the member back.
* The text inside a kept shared item can still contain the member's name.
* An erasure made while the knowledge graph is off stays owed, and is finished when the graph runs again.
* The household copy of a transferred item gets a new id, so an old link to it (for example in a chat answer) no longer opens it. Projects and chats that use the document as a file follow it.
* A Lumogis older than this version refuses an archive that holds the new `document_files` section. Import does not put the original files back; the receipt says how many there were.

## Amendments

* **2026-12-23:** Vectors are erased from every collection the product creates (`embedding_readiness._EMBED_COLLECTIONS`, `memories` included), not from the export's shorter list; a test fails when a collection is written to but not erased. The export's list is unchanged.
* **2026-12-23:** A kept shared project keeps its link to every document that still has a household copy, whoever it belongs to, not only to the deleted member's own kept copies. Links to documents that are erased go.
* **2026-12-23:** "Erased without anyone having to remember it" holds for tables with a `user_id` column. A table that names the member some other way, or a new folder of member files, has to be added to erasure by hand.
* **2026-12-24:** The export holds or names every file the member gave Lumogis, not only those with a document or chat row: it walks the upload, note-media and moved-aside folders that the erasure deletes, so whoever stores a member's file in a new place adds it to both. Lumogis's own files (the weekly review, earlier archives) are not in it. Two exceptions: of a file attached to a mail that is not sent yet, only the name is in the rows, and a file from before sign-in that no row names stays on the server when the account is deleted. A part that cannot be read is named in the manifest and the README. A transfer now moves chat and project links only once the household copy of the new document exists: chats of other members keep showing it, and a transfer that stops half way keeps the project links.
