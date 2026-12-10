# ADR-325: Every capture is a note that chat can use as soon as it is saved

**Status:** Finalised
**Created:** 2026-12-08
**Last updated:** 2026-12-08
**Decided by:** planning and plan review (Thomas, 2026-12-08, decisions S1–S8 and D1), confirmed by implementation
**Finalised by:** verification 2026-12-08 (claude-opus-5-5)
**Amends:** ADR 324 (decisions 4, 6, 8 and 9 are superseded; 1–3, 5 and 7 stand); ADR 161 (decisions 2 and 3, the Inbox commit step and the read-only Archive, are superseded in full)

**Linear:** LUM-977 (step 2a of the capture redesign, server side); LUM-91 (delete a note that is in chat)

## Context

Until this step a capture waited in the **Inbox** until the member pressed **Add to memory**, which wrote a personal `notes` row and one Qdrant `conversations` point (ADR 255) that chat recall reads. ADR 324 then made a note in memory editable, but it failed closed: if the embedder or Qdrant was down, the edit answered 503 and nothing was saved.

Notes that replace Google Keep need the opposite. Lumogis Web will save on every pause in typing (step 2b), so a save cannot fail because a background service is down, and a note should be usable in chat without a second step. Chat recall trusts the point's text and does not re-read Postgres, so whatever is in the point is what chat repeats.

## Decision

1. **Every capture is a note in chat on save.** `POST /api/v1/captures` inserts the row with `in_chat = true` and `status = 'indexed'`, commits, and then syncs chat recall once. An empty note is allowed (the editor attaches a photo or starts a recording before any text exists); the legacy `/text` alias still requires text. `status` is now a legacy field: every row is `indexed`, and clients must not drive UI from it.
2. **One sync function.** `services/capture_recall.py` `sync_note_recall` is the only code that writes a note's personal point, inserts a capture's `notes` row, or removes household copies because of the in-chat switch. It runs under the capture row lock (`SELECT … FOR UPDATE`) and is safe to run any number of times. Imports run one way: routes → `capture_recall` → `captures`.
   - **In chat, with words:** the personal `notes` row and point hold the recall text (title, text, `URL: …`, complete transcripts). The point is cleared, by id and by payload, before it is rewritten, so a point left under an older id cannot keep old wording.
   - **Out of chat:** no personal point and no household copy. Each copy's point is deleted by id first; the copy rows are removed only once every point is gone, so a failed delete is retried.
   - **No words:** no points. Household copy rows stay (the note is still shared) and their text, like the personal row's, is set to `''`, which means "a note with no words".
3. **A save always commits** (supersedes ADR 324 decision 4). If the embed or the upsert fails, the note's personal point and its household copy points are deleted, so chat recalls nothing for it rather than its old wording, and the row is marked `recall_state = 'catching_up'` with a backoff (`30 s · 2^(attempts−1)`, capped at one hour). An APScheduler job, `capture_recall_sweep`, syncs up to 50 due notes a minute; any later save also retries. The sweep never gives up: at 20 attempts it logs one ERROR and keeps retrying at the cap, because the fix is starting the embedder and the note must then come back by itself. `recall_error` holds a fixed code and an exception class name, never the exception's message.
4. **Embedder circuit breaker.** After an embed failure, saves skip the embed for 60 seconds and go straight to `catching_up` (without counting an attempt), and the sweep stops its batch at the first embedder failure. A hung embedder therefore holds at most one save per note for its timeout.
5. **No audit row per save** (supersedes ADR 324 decision 6). Autosave would flood the audit log. The in-chat switch (`capture_chat_switch`), the older-notes answer (`capture_older_notes`) and delete (`capture_delete`) are audited, without note text.
6. **The in-chat switch.** `PATCH /api/v1/captures/{id}` takes `in_chat` (an explicit `null` is refused). Off removes the personal point and the household copies. On restores the personal point only and never re-shares. Publishing a note that is out of chat, or has no words, is refused with 409 `note_out_of_chat` / `note_empty` by the `notes` publish guard in `routes/scope.py`.
7. **Existing notes (D1).** Migration 096 moves notes still waiting in the Inbox (`pending`) **out of chat** with a one-time offer (`older_note_offer`); `GET`/`POST /api/v1/captures/older-notes` count and answer it, per member. Notes whose Add to memory had failed go **into chat** and the sweep embeds them. The migration first narrows the `updated_at` trigger to title, text, link, tags and kind, so recall bookkeeping, the switch and this move do not change a note's "last edited" time.
8. **Attachments, transcription and delete work on every note** (supersedes ADR 324 decisions 8 and 9). A new recording is transcribed automatically after upload (a background task); its transcript joins the recall text when it completes. A transcription that fails leaves a `failed` transcript row that a retry updates. Photos add no recall text. `PATCH` no longer answers 422 `capture_no_indexable_content` or 409 `capture_note_missing`: an empty note is allowed and a missing note row is recreated by the sync.
9. **Delete removes the note everywhere** (LUM-91). Under the row lock: the personal point first, then each household copy's point; if any cannot be deleted the API answers 503 `note_delete_unavailable` and the note is kept. Then the `notes` row (household copy rows cascade), the capture, its attachments and transcripts, and after commit its files. A failure after a point was deleted marks the note `catching_up`, so the sweep restores the point.
10. **No `NOTE_CAPTURED` on automatic recall.** A save embeds only; it makes no graph or AI model call. `POST /api/v1/captures/{id}/index` is retired and answers 409 `capture_indexed`, except for a `pending` or `failed` row an older Core wrote, which it switches into chat.

## Alternatives considered

- **Recall the old wording until the catch-up succeeds** (rejected). Chat would repeat values the member had just corrected.
- **Fail the save when recall cannot be updated** (ADR 324, superseded). Autosave cannot fail during an embedder outage.
- **Re-share a note when it is switched back on** (rejected). Sharing stays a deliberate act.
- **Keep going with the delete when a household copy's point cannot be deleted** (planned, not shipped). Once the rows are gone nothing would retry the point, so a deleted note could stay in the household's chat recall; the delete is refused instead.
- **A durable queue for automatic transcription** (not chosen for this step). A restart mid-transcription leaves a recording without a transcript; the transcribe route retries it.
- **Stop the sweep after N attempts, like the other sweepers** (rejected). A note must come back into chat by itself once the embedder runs again.

## Consequences

- After any save, switch-off or delete, chat no longer recalls the note's old wording, for the owner or the household, including when one Qdrant delete fails (proven against real Postgres and Qdrant in `orchestrator/tests/integration/test_capture_edit_recall_live.py`).
- **OpenAPI break, accepted.** `CaptureCreated.status` widens from the constant `"pending"` to `"pending" | "indexed"`, and the server sends `"indexed"`. oasdiff reports this as breaking (`response-property-const-removed`, `response-property-enum-value-added`). Lumogis Web is the only client and its types are regenerated in the same change, so the break is accepted; the push that lands it fails the OpenAPI breaking check once.
- **Known residual:** the publish guard takes no lock, so a switch-off that commits between the guard and the projection can leave one household copy of an out-of-chat note. The note's next sync removes it.
- **Known gap:** automatic transcription is not durable, and recordings moved by D1 without a transcript are not transcribed automatically.
- **Known gap:** the graph's Note node of a deleted note stays. It holds no text, so nothing recalls it.
- **Cost:** one embed per text-changing save, inline, under the capture row lock and one pooled database connection. Only saves of the same note wait on that lock.
- **Rollback:** an older Core ignores the new columns. Its Inbox is empty, it shows notes that are out of chat as "In memory" although chat cannot recall them, and editing one answers its old 409 `capture_note_missing`.
- `projection.refresh_note_projection` raises `NoteProjectionStale` when the embedder is unavailable; any future caller must catch it.

## Status history

- 2026-12-08: Decided in planning (questions S1–S8 answered by Thomas) and plan review.
- 2026-12-08: Finalised by verification. Implementation matches the decision; delete refuses rather than continues when a household copy's point cannot be deleted (stricter than planned).
