# ADR-329: "Learn from this note" picks out a note's entries on request and keys them on the note itself

**Status:** Finalised
**Created:** 2026-12-09
**Last updated:** 2026-12-09
**Decided by:** planning and plan review (Thomas, 2026-12-08 and 2026-12-09, decisions D1–D8; planner calls P1–P13 flagged for his review; one critique and arbitration round), confirmed by implementation
**Finalised by:** verification 2026-12-09 (claude-opus-5-5)
**Amends:** ADR 324 (decision 6: an edit still starts no entity extraction, but a member can now ask for one) and ADR 325 (decision 10: a save still fires no `NOTE_CAPTURED`; "Learn from this note" now does)

**Linear:** LUM-977 (step 4 of the capture redesign); LUM-1074 (the date check read a column that does not exist; fixed here)

## Context

Since ADR 325 every note is in chat recall as soon as it is saved, and a save makes no AI model call. Documents and chats also feed **What Lumogis knows**: the local model picks out the people, organisations, projects and ideas they mention, and each entry lists where it was mentioned. Notes had no way in. The old "Add to memory" path did run extraction on a save, but ADR 324 and ADR 325 removed it, so that writing a note never costs a model call the member did not ask for.

Three facts shaped the design. A `notes` row exists only while a note is in chat, so it cannot be the evidence a note's entries hang on. Entity extraction returned an empty list both when the model found nothing and when it failed, so any caller that removes links the latest pass did not name could delete good links on a model failure. And the knowledge graph's date check had a `NOTE` branch that read `notes.content`, a column that does not exist; it never ran, because nothing wrote `NOTE` evidence.

## Decision

1. **Learn is a member's request, never a side effect of a save.** `POST /api/v1/captures/{id}/learn` (member session, own note only, 404 otherwise) answers **202** with one of `queued`, `pending` (a Learn for this note is already waiting or running), `up_to_date` (learned, and the text has not changed since), `empty` (no title, text or complete transcript; a link alone is not enough) or `unavailable` (no model may run the member's entity extraction: none configured, or privacy mode blocks it). A checklist answers **409** `note_is_checklist`, using the same test of the text as Lumogis Web (ADR 327). A save, the **Use in chat** switch and pinning still learn nothing. Each press writes one audit row, `capture_learn`, with the note id and the answer, never the text.
2. **Learn runs as a background job and reads the text when it runs.** The `note_learn` batch job carries only the note id. It reads the same text chat recall reads (title, text, `URL: …` line and complete transcripts), runs the four entry types documents and chats use (PERSON, ORG, PROJECT, CONCEPT) on the local `entity_extraction` model, and stores the entries personal to the note's author. The job never holds the note's row lock across the model call: its last step takes the lock, then prunes and stamps the note, or, if the note was deleted meanwhile, removes what it just wrote.
3. **A note's entries hang on the note's own id.** Relations use `evidence_type = 'NOTE'`, `relation_type = 'MENTIONED_IN_NOTE'` and `evidence_id = captures.id`, so Learn works in or out of chat, and switching chat off leaves the entries alone. `MENTIONED_IN_NOTE` joins the allowed edge types in Core and in the graph service. Any reader of `NOTE` evidence joins `captures`, not `notes`. A shared note's entries stay personal to its author.
4. **Learn state is four columns on the note, reported as one value.** Migration 098 adds `learned_at`, `learned_hash` (SHA-256 of the text the job read), `learn_state` (`queued`, `learned` or `failed`) and `learn_job_id`. The API reports `learn_status`: `never`, `learning`, `learned`, `changed` (the text now differs from what was learned) or `failed`. A queued Learn whose job is dead, missing or finished without moving the state on reads `failed`, so the editor never shows "Learning…" for ever. The join to the job is bounded by kind, member and note id, because a member export carries notes but not jobs. List rows report `learned` (learned at least once). Clients never work out "changed" themselves. A Learn does not move the note's edit time.
5. **Learn again replaces this note's contribution, and a failure removes nothing.** After a pass, the note's links the pass did not find are dropped. Entity extraction gains a strict mode for callers that prune: it raises on a model, reply or parsing failure, and on a reply with items but no usable entry, and returns an empty list only when the model really found nothing. Storing gains the same rule (`raise_on_error`). A failed pass raises, the queue retries it (three attempts), and nothing is pruned; no model for the member marks the note `failed` without retries. **Document re-reads use strict extraction too**, so a model failure no longer drops a document's links.
6. **Deleting a learned note removes the entries only it mentioned.** Inside the delete's transaction, under the member's entry lock, the note's relations go and its orphan entries are deleted through the same pipeline a member's own entry delete uses (household copies, typed links, chat references, merge history, a tombstone, then Qdrant and graph clean-up after the commit, retried by the sweep). An entry is kept when it has another mention, a household copy the member shared, or a typed link. No "won't learn this name" block is written: deleting a note is not refusing a name. A database error or a member-lock wait over five seconds rolls the whole delete back and answers **503** `note_delete_unavailable`.
7. **"Mentioned in" lists notes for their owner only.** An entry's mentions gain the kind `note` (title, else the first line with words, else "Note") and a `note` count; Lumogis Web links it to the note. Another member viewing a shared entry never sees that a private note names it.
8. **`NOTE_CAPTURED` now means "Learn stored entries from this note", and its `note_id` is the capture id.** It fires after the job's last step commits, only when the pass stored at least one entry and the note still exists. A future producer for a `notes` row needs a new event or field. With the in-process knowledge graph and `LUMOGIS_FF_TEMPORAL_KG` on, the date check runs on the note: it reads the note's text by capture id (LUM-1074) and resolves relative dates ("yesterday") against when the note was written (`coalesce(captured_at, created_at)`), on the live path and in the hourly sweep. The temporal model tasks are local-only, so note text stays on the box.
9. **Lumogis Web.** The open note shows the Learn control under **Use in chat**: **Learn from this note**, **Learning…**, **Learned**, "Changed since Lumogis learned from it" with **Learn again**, or **Try again** after a failure. It is not offered on a checklist, a note not yet on the server, or a note without words, and it is disabled offline or while the screen has unsaved changes. Cards carry a **Learned** mark.

## Alternatives considered

- **Learn on every save** (rejected, decisions of 2026-12-08). It would bring back a model call on each autosave, which ADR 325 removed.
- **Hang entries on `notes.note_id`** (rejected). That row exists only while a note is in chat, so switching chat off would orphan the entries.
- **Hold the note's row lock across extraction** (rejected). Autosave would wait for the model.
- **A separate "Forget what Lumogis learned" action** (deferred). Deleting the note covers it for now.
- **Protect an entry on note delete when its summary or name was edited** (rejected for now). Automatic consolidation also writes summaries and bumps the version, so there is no clean "the member touched this" signal. Typed links do protect an entry.
- **Places as a fifth entry type, and sharing a shared note's entries with the household** (deferred to later LUM-977 work).
- **Remove the graph's bare `Note` node the hourly reconcile writes for each note in chat** (left as is).

## Consequences

- An entry that only a deleted note mentioned is deleted with it, even if the member renamed it or its summary was written. This is a known loss, accepted by Thomas on 2026-12-09.
- A pruned link's `MENTIONS` edge stays in the graph until the entry is deleted or merged, and a deleted note's `Note` node stays, as after a document re-read or purge. An in-chat note can have two `Note` nodes: the reconcile's, keyed by the `notes` id, and Learn's, keyed by the capture id.
- Three rare races remain (recorded at `services/note_learn.py`): a late `ENTITY_CREATED` can re-stub a graph node for a note deleted mid-Learn; a Learn of another note can link an entry in the instant a delete removes it; and a merge between the job's store and its last step can drop the note's link to the winner until the next Learn.
- Each Learn again re-runs the date check (one extraction and at most one judge call on the local model).
- A model that keeps answering with nothing usable leaves the note `failed` after three attempts, rather than reporting that it found nothing.
- Document purge shares the orphan query with note delete, but keeps its own delete arm, which leaves typed links and chat references to a deleted entry behind (noted in `services/document_purge.py`).
- The `MentionKind` response enum gains `note`: an additive response change, accepted as a break in the OpenAPI check because Lumogis Web ships in step.
- **Known gap:** the unit and live tests fake the model. What the shipped local model picks out of a short note is checked by hand at release (release manual checklist, MS-NOTES-LEARN).

## Status history

- 2026-12-09: Decided in planning and plan review (self-review, one critique and arbitration round).
- 2026-12-09: Finalised by verification. Implementation matches the decision. It added three things: a reply with items but no usable entry counts as a failure in strict mode; a job whose note is already gone removes any links an earlier attempt stored; and the job join is also bounded by the note id. Verification moved the evidence type in the shared orphan query into a bound parameter, and made the live Learn tests set aside other tests' waiting jobs.
