# ADR-324: A note in memory can be edited, and the edit replaces its text in chat recall

**Status:** Finalised
**Created:** 2026-12-08
**Last updated:** 2026-12-08
**Decided by:** planning and plan review (Thomas, 2026-12-08), confirmed by implementation
**Finalised by:** verification 2026-12-08 (claude-opus-5-5)
**Amends:** ADR 161 (the archive is no longer read-only)
**Amended by:** ADR 325 (decisions 4, 6, 8 and 9 are superseded: a save always commits and recall catches up, no audit row per save, empty notes are allowed, attachments and delete work on every note)

**Linear:** LUM-977 (step 1 of the capture redesign)

## Context

ADR 161 made the capture **Archive** a read-only receipt: once a capture was added to memory (`status = 'indexed'`), `PATCH /api/v1/captures/{id}` answered 409 `capture_indexed_not_editable` and Lumogis Web offered only **Close**. That fits an audit trail, but not notes people keep and correct, as they would in Google Keep (LUM-977).

Adding a capture to memory writes two copies of its text that chat recall reads:

- a personal `notes` row;
- one Qdrant `conversations` point at a deterministic id (`note_conversation_point_id`, ADR 255), whose payload `summary` is what `retrieve_context` returns. Recall shows that payload text directly; it does not re-read Postgres.

A note shared with the household also has a `notes` row per scope (`published_from` = the personal note) and its own point. An edit that changed only the capture row would leave chat recalling the old wording, for the owner and for the household.

## Decision

1. **`PATCH /api/v1/captures/{id}` accepts indexed captures.** Same body (`text`, `title`, `url`, `tags`; field presence means change). Pending and failed captures behave exactly as before.
2. **One transaction under the capture row lock** (`services/captures.py` `_patch_indexed_capture`): `SELECT … FOR UPDATE`, merge and validate the body against the locked row, update `captures`, rebuild the recall text with the same function Add to memory uses (`_combined_capture_memory_text`: title, text, `URL: …`, complete transcripts), update the personal `notes.text`, then embed and upsert the personal point (`_upsert_note_recall_point`, which Add to memory now also uses). Concurrent edits of one note therefore land in one order in both stores.
3. **The previous text is replaced, not versioned.** There is no `note_versions` table.
4. **Fail closed when recall cannot be updated.** If the embedder or Qdrant fails, the transaction rolls back and the API answers **503 `recall_update_unavailable`**; nothing is saved and the typed text stays in the form.
5. **No recall work when the recall text is unchanged.** A tags-only edit, or one that normalises to the same text, does not embed and writes no point.
6. **An edit replaces text only.** It fires no `NOTE_CAPTURED`, starts no entity extraction or graph work, and leaves `status`, `indexed_at`, `last_error` and `graph_projected_at` alone. One audit row, `capture_recall_update`, records the capture id, note id and character count, never the text.
7. **Household copies are refreshed in place, never re-created.** After commit, each existing shared or system copy is refreshed by `services/projection.py` `refresh_note_projection`, which follows the update-only pattern of `refresh_entity_projection`: copy the live personal text into the existing projection row, write the point, then re-check that the row still exists. Because recall trusts the point's text, a point that cannot be rewritten is **deleted** rather than left holding the old text (embedder unavailable, upsert error, or projection UPDATE error). Each refresh re-takes the capture row lock in its own short transaction, so refreshes and edits of one note are serialised. A refresh failure is logged at ERROR and never fails the edit.
8. **Errors.** 404 `capture_not_found` (bad id or another user's capture), 409 `capture_note_missing` (the note row behind an indexed capture is gone), 422 `capture_no_indexable_content` (the edit would leave nothing to recall, for example a photo-only note with its title cleared), 503 `recall_update_unavailable`. A photo or voice capture keeps its `capture_type` when its words change, on pending and indexed edits alike.
9. **Lumogis Web.** The Archive detail (`CaptureArchiveDetail.tsx`) has Title, Note and Link fields and a **Save** button, which is disabled until something changes. Attachments, Delete and Add to memory are still not offered there, and the API still refuses them on indexed captures (409).

## Alternatives considered

- **Keep versions of a note's text** (not chosen). Keep does not keep versions, and a later autosave would create one per pause in typing.
- **Refuse edits while a household copy exists** (not chosen). Refreshing the copy in place keeps sharing useful and never re-shares an unshared note.
- **Save now and update recall later** (not chosen for this step). It needs a "recall out of date" marker and a retry. A later capture step that adds autosave will need it, because autosave cannot fail during an embedder outage.
- **Embed outside the lock** (not chosen). The recall text depends on the locked row; embedding outside it would let an older edit's point land last.
- **Leave the household point alone when the embedder is down** (not chosen). The point would keep showing the old text to household members.

## Consequences

- After a successful edit, the owner's and the household's chat recall return the new wording, not the old (proven against real Postgres and Qdrant in `orchestrator/tests/integration/test_capture_edit_recall_live.py`).
- **Known limit:** a chat that already discussed the note keeps its own session summary, which may still quote the old wording.
- **Residuals:** a Qdrant upsert that times out but still applied, or a commit that fails after the upsert, can leave the personal point holding text that was not saved, until the next edit that changes the text. A household copy whose refresh failed, or whose point was deleted, stays stale or missing from household recall until the next text-changing edit or a republish.
- **Known gap:** publishing a note takes no capture lock, so a publish that read the text just before an edit can write the old text into the household copy. Documented at `_refresh_note_household_copies`.
- **Cost:** one embed per text-changing save, done while holding the capture row lock and one pooled database connection. Only edits of the same note wait on that lock.
- **Known race (unchanged):** Add to memory takes no row lock, so a PATCH of a pending capture landing during Add to memory changes the capture but not the new note. Documented at `index_capture`.
- Delete, attachment changes and transcription on indexed captures still answer 409.

## Status history

- 2026-12-08: Decided in planning (five questions answered by Thomas) and plan review.
- 2026-12-08: Finalised by verification. Implementation matches the decision.
- 2026-12-08: Decisions 4, 6, 8 and 9 superseded by ADR 325.
