# ADR-326: The notes page writes every note to the device first and uploads it from there

**Status:** Finalised
**Created:** 2026-12-08
**Last updated:** 2026-12-08
**Decided by:** planning and plan review (Thomas, 2026-12-08, decisions T1–T7, S6, S8 and D1; the remaining calls are planner defaults flagged for his review), confirmed by implementation
**Finalised by:** verification 2026-12-08 (claude-opus-5-5)
**Amends:** ADR 161 (the Web half: the Compose, Inbox, Outbox and Archive tabs are gone); ADR 030 (the Phase 5 note "bounded IndexedDB staging + manual sync": device notes now upload by themselves while Lumogis is open); ADR 325 (decision 1: a create that carries only `client_id` always replays)
**Amended by:** ADR 327 (decision 3: the fields a note sends include `pinned`; decision 7: an additive note field needs no new store format)

**Linear:** LUM-977 (step 2b of the capture redesign, Lumogis Web)

## Context

ADR 325 made every capture a note that chat can use as soon as it is saved, so the server side of notes that replace Google Keep was in place. Lumogis Web still showed the old capture page: a Compose form with a Save button, an Inbox, an Outbox of rows waiting on this device, and a read-only Archive.

Keep-style notes save as you type, take photos and voice before any words exist, and keep working offline. On the old page, words could be in at least four places at once (component state, a draft, an outbox row, the server), each owned by different code. No single place could say whether a word was safe.

## Decision

1. **One owner for unsent content.** Every unsent word, title, link, **Use in chat** choice, photo and recording lives in one place: the device-note store (IndexedDB, `src/pwa/captureOutbox.ts`). This holds for new notes, offline notes and edits of notes already on the server. The editor writes there first: 300 ms after typing stops, and at once for a photo, a recording or a switch change. One upload protocol, `syncDeviceNotes`, is the only code that sends note content to the server. Delete, removing an uploaded attachment, Transcribe and the older-notes answer are not content. They run online only and fail visibly.
2. **An upload never destroys the row it sent.** An acknowledged upload makes the row **clean**: `acked_rev` becomes the `rev` that was sent, and uploaded attachments keep their server ids and lose their bytes. Every content write moves `rev`, so a change made during an upload keeps the row pending. Clean rows are removed when the editor closes, when the note is deleted, at sign-out, and by a purge one hour after their last write.
3. **Create is empty; words go by PATCH.** A new note is created with `POST /api/v1/captures {client_id}` and nothing else. Its content follows in a `PATCH` that carries only the fields that differ from what the server last acknowledged. Two devices that edit different fields both keep their change. The same field is last-writer-wins, as in Keep. On the device, each write applies only the fields it changed, so two tabs editing different fields keep both.
4. **Three server fixes make every call idempotent.**
   - A body with `client_id` and no content is always a replay (200 with the existing id), whatever the note holds now. A body with content keeps the 409 identity check.
   - The capture and attachment inserts use `ON CONFLICT … DO NOTHING`, and a lost race answers 200, not 500.
   - Upload MIME parameters are dropped before matching (`audio/webm;codecs=opus` is `audio/webm`).

   Caddy's CSP gains `media-src 'self' blob:` so recordings play from an object URL.
5. **Uploads run while Lumogis is open, never from a service worker.** The signed-in shell uploads waiting notes on sign-in, on `online`, when the app comes back to the front, 2 s after a change made in this tab, and every 60 s while rows wait. A connection failure (network error, 429, 502 or 504) stops the run and backs off from 30 s, doubling to 15 min. A 500, 503 or timeout backs off that row only. Across tabs, a row is sent by one tab at a time under a lease that outlives each request's timeout. An automatic run skips any row that has an open editor in its tab.
6. **Routes and offline behaviour.**
   - `/capture` is the grid. `/capture/new`, `/capture/device/<id>` and `/capture/<id>` are one editor, which replaces its own URL as the note moves on, so a reload reopens the same note.
   - On phones the editor hides the tab bar.
   - A note on the server opened while it cannot be read (offline, or the read fails) opens **read-only**. An edit already in progress keeps going on the device.
   - An empty new note closed with Back is removed. Any doubt keeps the empty card.
7. **Store format v2 under a new key prefix** (`lumogis:capture-notes:`). An older Web after a rollback cannot read a row it would not know how to sync. Its notes are hidden, not lost. v1 outbox rows and the old compose draft are moved to v2 the first time the new code lists the store. The owner rules of LUM-886 are unchanged.
8. **Sign-out keeps only what can be the only copy.** Rows with unsent content stay on the device for their owner. Clean rows go. An upload that finishes after its member signed out removes the row it made clean. A row pending only because of a rejected photo keeps the item but loses its text.
9. **Server save rate.** Each PATCH embeds the note inline (ADR 325). On the default CPU embedder the PATCH p95 was measured from 0.9 s (a private 2,000-character note) to 6.5 s (a shared 32,000-character note), above the 2 s threshold set in planning. So the editor sends at most one PATCH per note at a time: 3 s after typing stops, or every 10 s during continuous typing. A slow embedder delays only that note's next save, never typing.

## Alternatives considered

- **Keep drafts in `drafts.ts` and send from the component** (rejected). That gives no single owner of unsent words, and a long note's JSON draft is truncated at the draft size cap.
- **Delete the row after upload** (rejected). The next keystroke would race the delete. A clean row stays writable instead.
- **Background Sync or a service-worker upload** (rejected by Thomas). Nothing uploads while Lumogis is closed.
- **Web Locks instead of row leases** (rejected). They are not available on plain HTTP, the default install.
- **Version checks or conflict prompts between devices** (rejected). Changed-field PATCH and last-writer-wins, as in Keep.
- **Ship an online-only editor first** (rejected). The online editor already writes through the device store, so a first half would ship on a protocol the second half replaces.

## Consequences

- Media passes through IndexedDB even online. A device store full of pending media (100 MiB in total) refuses a new photo until something uploads.
- Offline notes work only while Lumogis is already open and signed in. A reload offline stops at the start screen, because sign-in needs the server. Nothing kept on the device is lost by that.
- Household copies of a shared note follow the author's saves, half-finished text included, as ADR 325's save-on-pause contract implies.
- **Closed gap** (was: on a stack where no embedder has ever run, the `conversations` collection does not exist, so delete answered 503 `note_delete_unavailable` and switch-off stayed "Not in chat yet"): a missing collection now counts as nothing to delete ([ADR 331](331-lum-1075-qdrant-missing-collection-delete.md)).
- **Known gap:** the keyboard on **+**, the camera and microphone pickers, and recording playback on real iOS and Android are checked by hand at release (release manual checklist). Browser automation cannot exercise them.
- `POST /api/v1/captures/{id}/index` and the legacy `status` column have no Web caller left.

## Status history

- 2026-12-08: Decided in planning and plan review (three review rounds).
- 2026-12-08: Finalised by verification. Implementation matches the decision. The sync debounce is 3 s, by the measured-latency rule. Verification added decision 8's "upload that finishes after sign-out" rule.
- 2026-12-09: Amended by ADR 331 verification: the missing-collection known gap is closed.
