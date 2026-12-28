# ADR-347: Library documents attached to a saved chat; the unsaved document chat retired

**Status:** Finalised
**Created:** 2026-12-15
**Last updated:** 2026-12-15
**Decided by:** exploration (claude-opus-5-5); revised in plan review (round 1)
**Finalised by:** verification 2026-12-15 (claude-opus-5-5)

**Amends:** [ADR 291](291-lum-1017-chat-attachments.md) (chat attachments: a second, file-less kind), [ADR 101](101-lum-175-document-chat-mode.md) (document chat mode: retired), [ADR 106](106-lum-504-unscoped-auto-rag.md) (the scoped branch it sat beside goes away).

**Linear:** LUM-1030

## Context

Lumogis had two ways to ask about a document. A file attached in a saved chat is read at once, kept with the chat and answered from (ADR 291). A document already in the Library could only be asked about in the separate document chat (ADR 101). That chat saved nothing, answered from scoped chunks only, and was a branch of its own in the chat request (`document_id`, refused together with a saved chat). No page in Lumogis Web linked to it any more.

The attachment table assumes an uploaded file that the member owns. A Library document may be large. It may belong to another member who shared it with the household (a projection row and projection chunks, [ADR 155](155-lum-157-document-content-projection.md)), and the reader has no file of their own for it. It may come from email or paperless, where the chat router keeps it local. It can also be deleted or unshared while a chat still names it. The chat delete and the 24-hour sweep unlink the files of rows that were never filed, so a Library row must never look like one of those.

## Decision

**A Library document is attached as a `library` kind of chat attachment that holds the document's id, no file and no text. Its text is read on every turn from what the reader can see. The document chat page is removed, the `document_id` request field is refused, and the old address opens a new saved chat with the document attached.**

- `chat_attachments` gains `source` (`upload` | `library`) and `document_id` (the `file_index` id the member picked, no foreign key), migration 101. A table check makes a Library row carry a `document_id`, `size_bytes = 0` and status `ready`, and never a `stored_path`, `filed_at`, `text` or ingest job. Every hook that unlinks or tracks files keys on the path, so it skips Library rows by construction. The Data check ([ADR 314](314-lum-1051-data-check-chat-attachments.md)) is unchanged, because nothing is written under `uploads/`.
- `POST /api/v1/chat/attachments/library` with `{document_id}` creates a ready row after a visibility check (404 `document_not_found` when missing or not visible, indistinguishable) and a check that the document has chunks (409 `document_not_indexed`). A Library row counts towards the 20 pending rows per member and adds no bytes. Binding, earlier attachments on the shown path, fork and replace copies, chips and the 10-per-message cap are the upload paths, unchanged.
- One message may not name the same Library document twice (422 `duplicate_document`). Across messages it may.
- On each turn a Library row is re-checked against the reader's visibility. Its text is the document's chunks in order, read in windows of 100 chunk indexes from the picked row's `(file_path, scope, owner)` and stopped at the attachment share, capped as for uploads. It goes in whole when it fits; otherwise the beginning plus the question's scoped chunks of that same copy. Router labels come from the document's path (email documents stay local under Auto), not `attachment_text`.
- A document the reader can no longer see is **not refused** at send time: it adds nothing to the turn, the answer carries a note that it was not available for this answer, and the saved chip reads "No longer available". A refusal would block for good an Edit or Retry of an older message whose document has since gone.
- One read per document per turn: when the same document is on the path twice (two messages, or the owner's personal id and the shared projection id), the newest row is read and the others dropped. Once the Library text loaded in a turn reaches the attachment share, further Library rows are not read.
- The ordinary document search of a turn with attachments skips hits on a document that an attachment already put text in (whole or partial). This applies to uploads too, through their filed copy. A turn without attachments is unchanged.
- The scoped retrieval of an **uploaded** file that does not fit is narrowed to the member's own personal copy, so an upload that was later shared is not read twice by its owner.
- The scoped source-only injection and the `conversation_with_document_unsupported` refusal are removed. `ChatCompletionRequest.document_id` stays in the schema as a retired field: a request that sets it is refused with 422 `document_chat_removed` before anything is saved, which names the replacement. Keeping the property means the published schema loses nothing, so clients see a named refusal rather than an unknown-field error. In Lumogis Web, the document page gains "Ask about this document" (shown when the document has chunks) and `/documents/:id/chat` redirects to a new chat with the document attached.

## Alternatives Considered

- **A separate link table for Library documents:** a second binding, read and copy path beside the one that already handles versions and forks correctly.
- **Copying the document into a new upload:** files it into the Library twice, and copies a shared document into the reader's personal Library, where an unshare no longer reaches it.
- **Storing the text in the row at attach time:** the reader would keep a shared document's text after an unshare unless every reader's rows were cleaned.
- **Scoped retrieval only, as the document chat did:** a short document whose chunks miss the relevance floors would answer with nothing.
- **Keeping `document_id` and having Core create the saved chat:** Core would mint chat and message ids, which the client owns.
- **Keeping the document chat and adding saving:** two chat surfaces stay.
- **Refusing a send whose Library document has gone:** blocks Edit and Retry of older messages for good; rejected in favour of the answer note.
- **Deleting `document_id` from the request model:** fails the breaking-change check on the published schema and gives old clients only a generic unknown-field error.

## Consequences

**Easier**
- One chat surface. Answers about a Library document are saved, listed and continued like any chat.
- Unsharing or deleting a document takes it out of every reader's chat context on the next turn, with no clean-up of reader rows.
- Projects can give a chat Library files through the same attachment kind (`source = 'library'` rows and the same live read).
- The chat request loses a branch and a budget table.

**Harder / accepted**
- Answers about a document are no longer source-only. The document comes first in the material, but memory, other documents and tools can also be used, as with an uploaded file. A turn with a Library attachment uses the chat model's normal tools setting (the document chat ran with tools off); the document's text sits in the untrusted envelope ([ADR 039](039-document-injection-sanitisation.md)) and Ask/Do still gates every write.
- Each turn with Library attachments reads their chunks again: one windowed read per document, stopping at the turn's share, at most about twice the share across all Library rows of a turn.
- A Library photo contributes its read text only; it is not sent as an image.
- A turn that runs during a re-ingest of the document may read a mix of old and new chunks; the next turn reads the new ones.
- The chip and the model's label keep the document name from attach time; a later rename is not picked up.
- Twenty unsent "Ask about this document" rows within 24 hours reach the pending cap (429).
- An admin who does not allow shared documents in their own view keeps only the beginning of a split shared document, because the scoped retrieval reads as a plain member.
- `/documents/5abc` now shows the not-found state instead of document 5 (one strict id parser for the address).
- Clients that sent `document_id` get a 422 `document_chat_removed`. The only first-party sender was the removed page. Removing the field later would be a breaking schema change of its own.
- The answer note reads "<name> was not available to Lumogis for this answer, so it answered without it.", not "is no longer available": a turn can also leave a Library row without text because the share was used up or the same document was read once already, which is not a deletion.

**Future work must know**
- A Library attachment's text is not kept with the chat. When the document goes, so does its content in the chat, unlike an uploaded file. Code that reads `chat_attachments.text` must handle a Library row's NULL text; its text exists only in the turn.
- The owner of a shared document can see both their own chunks and the shared copies under the same path. Reads must key on the picked row's scope and owner, not the path alone (`scroll_collection(scope=…)`, `retrieve_document_context(owner_user_id=…)`).
- `VisibleDocument`, `visible_documents` and `TurnAttachment.index_path` are the interface Projects builds on; add fields, do not rename them.
- A new writer of files under `uploads/` still has to join the Data check's tracked sources (ADR 314). Library rows write none.

## Revisit conditions

- **Households say answers about a document wander off it.** Then add a per-chat "only this document" switch rather than bring back a second surface.
- **Reading chunks on every turn shows up in turn latency** (for example many large Library attachments in one chat). Then cache the ordered text per `(document, ingest_version)` in process.
- **A vision model becomes the default** (LUM-1008). Then send Library photos as images, as uploads are.
- **More than the documents collection needs ordered or vector reads.** Then promote the scroll into the vector store port, as ADR 155 foresaw.

## Status history
- 2026-12-15: Draft created in exploration
- 2026-12-15: Revised during plan review, round 1 — `document_id` is kept in the schema as a retired field and refused with a named 422, instead of being deleted from the request model: deleting it fails the breaking-change check on the schema and gives old clients only a generic unknown-field error
- 2026-12-15: Finalised by verification — implementation confirmed the decision. Added from planning and implementation: the duplicate refusal within one message, the narrowed scoped retrieval of uploads, no refusal at send time with the answer note, one read per document per turn and the turn budget, the ordinary search skipping attached documents, and the windowed read. Implementation deviated in one wording: the answer note says "was not available … for this answer" because a turn-budget or duplicate drop is not a deletion
