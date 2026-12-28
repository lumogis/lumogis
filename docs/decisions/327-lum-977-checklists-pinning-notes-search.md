# ADR-327: Checklists are lines of a note's text, a tick is not an edit, and notes have their own search

**Status:** Finalised
**Created:** 2026-12-08
**Last updated:** 2026-12-10
**Decided by:** planning and plan review (Thomas, 2026-12-08, decisions T1–T2 and Q1–Q10; the remaining calls are planner defaults flagged for his review), confirmed by implementation
**Finalised by:** verification 2026-12-08 (claude-opus-5-5)
**Amended by:** [ADR 333](333-lum-977-search-page-finds-notes.md) (the last sentence of decision 4: the Search page now also finds notes, in its own group)
**Amends:** ADR 326 (decision 3: the fields a note sends now include `pinned`; decision 7: an additive note field needs no new store format, so an older Web still reads and syncs the row)

**Linear:** LUM-977 (step 3 of the capture redesign); LUM-1073 (the Search help text and glossary entries)

## Context

ADR 326 gave Lumogis Web a notes page that replaces Google Keep: a grid of cards and an editor that saves as you type, through a device-first store. Three Keep features were still missing: checklists, pinning, and a way to find an old note. The Search page searched documents, but its help text claimed it also searched notes and chats.

Two constraints shaped the design. Chat recall reads a note's text (ADR 325), so a checklist kept anywhere else would need a second path into recall. And the grid is ordered "newest edit first", so ticking an item or pinning a note must not count as an edit, or a list ticked in the shop would jump to the top.

## Decision

1. **A checklist is lines of the note's text.** Each item is one line, `- [ ] milk` or `- [x] eggs` (GitHub task-list syntax), in the order the member wrote them. A text is a checklist when it has at least one non-blank line and every non-blank line has that shape. A note is a list or text, never both. There is no new field and no new store format: the list reaches chat recall, the notes search and a later Keep import as ordinary text. Ticked items stay in the recall text, marked `[x]`.
   - **Checklist** is the first button under a note (then camera, photos, voice). Enter adds an item, Backspace on an empty item removes it, and ticked items fold into an "N ticked items" section. **Hide checkboxes** in the note's menu turns the list back into plain lines. Cards show the first eight open items, then "+ N ticked items".
   - The editor owns its item list while the note is open, so an empty item can be on screen while the saved text leaves it out. A list of blank items saves as empty text, so an empty new note is still not created (ADR 326 decision 6).
   - A tick changes one mark and nothing else in the text. Ticking and pinning happen only in the open note, not on the card.
   - Checklists are personal. Across two devices the whole text is last-writer-wins (ADR 326 decision 3).
2. **`updated_at` is the note's edit time, and a tick is not an edit.** Since migration 096 the `set_captures_updated_at` trigger fires only when the title, text, link, tags or type change. Migration 097 makes its text test ignore ticks: it compares the old and new text after reading every `- [x]` or `- [X]` at a line start as `- [ ]`. This trigger is the one place the rule lives. Lumogis Web mirrors it only to place an acknowledged save in its cached grid. Adding or deleting a photo or recording sets `updated_at` explicitly. Pinning and the **Use in chat** switch do not move it. A note's type is re-derived only when words or a link appear or disappear, so a pin or a tick on a note with a photo cannot change its type and move it either.
3. **Pinning.** `captures.pinned_at` (a timestamp, as chats use since migration 094) and `pinned` on the API: `PATCH /api/v1/captures/{id}` takes `pinned` (`null` is rejected), and list items and the detail carry it. The grid shows a **Pinned** section above **Others**, each newest edit first, with headings only while something is pinned. There is no cap. A pin is a note field in the device store, written at once like the **Use in chat** switch, so it works offline. On a new note with nothing in it yet, the pin waits in memory and is written with the first content.
4. **The notes search is the captures list with `q`.** `GET /api/v1/captures?q=` keeps notes whose title, text, link or a complete voice transcript contains `q`: part of a word, any case, LIKE wildcards matched literally, the caller's own notes only. `q` must be 2 to 200 characters after NUL characters are removed and the ends are stripped (422 `query_too_short` below 2). Results are not ranked. They come in the grid's order: pinned first, then newest edit, as the list without `q` now is too. The search box above the grid waits 250 ms after typing and keeps the words in the URL (`/capture?q=milk`), so Back from a note returns to the same results. Offline, it filters the notes kept on this device (their displayed words; no transcripts) and says so. The Search page stays a document search; its help text now says so and points to this box.
5. **One list of note fields on the device.** The device store and the note engine read one exported list of note fields. A new field is added there and in the empty defaults. Rows written before the field existed read it through one reader that fills the default, so the store format does not change for an additive field.

## Alternatives considered

- **A separate checklist field or JSON column** (rejected). Text lines give recall, search and import the list for free. A second representation would need its own path into each of them.
- **Mixed text and checkboxes in one note** (rejected, as Keep).
- **A new `edited_at` column** (rejected in plan review). Migration 096 already limited `updated_at` to content changes, so only ticks needed a rule, and that fits in the trigger.
- **Trigram indexes for the search** (deferred). The transcript arm stops Postgres combining the per-column indexes, and every index costs a write on each autosave. Measured without them: p95 58 ms over 5,000 notes for one member, against a 300 ms budget. The plan's rule is to add them, with a `UNION` form of the filter, if a measurement goes over.
- **Meaning (embedding) search in the notes box** (rejected). Part-of-word search keeps working with the embedder down, and it finds what Keep finds.
- **Searching only the loaded grid pages** (rejected). It would silently miss older notes.
- **Waiting for the Search page to group notes** (rejected). The box ships now, and that work later reuses the same server query.
- **Merging tick-only saves per line** (deferred). Last-writer-wins on the whole text can drop an item added on one device when a tick from another lands later. It is accepted for personal lists.

## Consequences

- A tick saves the whole text and re-embeds the note, like any save (ADR 326 decision 9).
- The search words are in the request URL, so Caddy's and the server's access logs record them, as they do for every other Lumogis search. The application itself never logs them.
- The search covers complete transcripts only. On the device it covers only the words kept there.
- **Known gap:** the on-screen keyboard in a checklist (Enter, Backspace, focus between items, predictive and non-Latin input) is checked by hand on real phones at release (release manual checklist, MS-NOTES-CHECKLIST). Browser automation cannot exercise it.
- Later Keep import writes lists in this text form and maps a pinned note to `pinned_at`. A later "learn from this note" step treats a checklist as not to be learned from, using the same test of the text.

## Status history

- 2026-12-08: Decided in planning and plan review (one critique and arbitration round).
- 2026-12-08: Finalised by verification. Implementation matches the decision. Implementation added the note-type rule in decision 2, so a pin or tick on a note with a photo cannot move it. Verification fixed background sync, which did not count an uploaded photo as an edit when placing the note in the cached grid.
