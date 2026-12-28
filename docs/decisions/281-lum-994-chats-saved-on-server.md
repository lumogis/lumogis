# ADR-281: Chats are saved on the server and summarised after a quiet period
**Status:** Finalised (canonical copy: `docs/decisions/281-lum-994-chats-saved-on-server.md`)
**Created:** 2026-11-23
**Last updated:** 2026-12-25 (amended)
**Decided by:** claude-opus-5-5 (exploration (LUM-994)), plan review R1/R2 arbitration
**Finalised by:** verification 2026-11-23 (headless; Passes 1–3 implemented on `agent/lum-994`)
**Amends:** ADR 074 (LUM-162 conversation history UI), ADR 156 (LUM-395 server-side conversation persistence)
**Linear:** LUM-994

## Context

In Lumogis Web an open chat lives in the tab's `sessionStorage` and the code treats that as the source of truth. The server receives a best-effort copy (`web_conversations` / `web_messages`, ADR 074 slice 2 and ADR 156), but the chat list reads only summarised `sessions` rows, so a chat appears only after the browser has ended it and a background job has summarised it. Closing the tab, opening a second tab or switching to the phone loses or hides the chat. Continuing a chat from History mints a new chat seeded with the old transcript.

Thomas decided on 2026-11-17 that chats must work the way Claude and ChatGPT do, and on 2026-11-21 that chats are kept until deleted. The constraints: everything stays local (summaries on-box, ADR 250); member isolation and household sharing (LUM-582) keep working; sign-out on a shared device still wipes local state (ADR 242); the summary job is the expensive step on a small home computer and must not run per message.

The scan also found two defects the new design must remove: summarising the same chat again adds 1 to every extracted entity's `mention_count` (and can promote a staged entity), and the user and assistant messages are written by two parallel requests with server `NOW()` timestamps, so their order is not guaranteed.

## Decision

The **server conversation is the source of truth**. `POST /api/v1/chat/completions` takes an optional `conversation_id` and saves the turn itself: the question before the model call (idempotent on the client's message id), the answer with its sources when the stream ends, and a partial answer marked `stopped` if the stream is cut. Messages carry a per-chat `seq` assigned under a row lock, and the read order is `seq`. The chat list is the caller's `web_conversations` that have messages, newest `last_message_at` first with cursor paging, unioned with the caller's own summary-only sessions from before (legacy) and with household-shared session projections as today; it no longer needs a summary. A turn names the last saved message the client had (`after_message_id`); a turn from a stale view is refused (409 `stale_history`), so two devices cannot answer from different histories. Lumogis Web reads the list and the open chat through TanStack Query, keeps the open chat id in the URL, continues a chat in place, renames and deletes from the list, and writes no transcript to `sessionStorage` or `localStorage` (old `sessionStorage` threads are uploaded once, then deleted). **A chat is summarised after 30 quiet minutes** by a Core job that runs every 5 minutes and builds the summary from the saved transcript (its own job kind, `chat_summary`, so an older Core image after a rollback leaves those jobs alone); starting a new chat asks for the summary straight away. Both triggers go through one function that does nothing when the chat is already summarised up to its current length (`summarised_message_count`) or a summary job is pending. An entity mention is counted once per `(entity, evidence_id)`, so a chat summarised again never inflates counts. A summary run records only the answers that had finished when it read the chat, an empty summary from a model is a failure that keeps the stored summary, and when no summary model is available to the member nothing is queued at all (no retry loop; Share says why). An answer that ends with no text is saved as an error, never as a complete answer, so it is not replayed to the model. **Chats from before this change are not summarised retroactively**: they enter memory only if the member continues them. Messages written through the legacy `POST /messages` route (the one-off upload of open-tab threads, old cached tabs, other clients) count as already summarised, because those clients summarise through `POST /session/end` or not at all.

## Alternatives Considered

- **The browser keeps pushing messages (fixed and ordered):** a closed tab or a backgrounded phone still loses the answer, and every future client must copy the sync logic.
- **A local-first sync engine (IndexedDB outbox, Yjs, PGlite):** chat cannot work offline because the model runs on Core, and it puts transcripts on shared devices' disks.
- **`sessionStorage` as a cache in front of the server:** two sources that disagree after a delete on another device.
- **Persisting conversation queries to `localStorage`:** transcripts on disk behind a cache buster that does not bust (`pwa/queryPersistence.ts`).
- **Summarise only on new chat / switch (today):** a chat whose tab was simply closed never reaches memory.
- **Summarise every N messages:** more local-model runs for half-finished summaries.
- **A delayed batch job per chat, rescheduled per message:** needs a dedupe key in the batch queue; the sweep needs only two columns.

## Consequences

**Easier**
- Closing the tab loses nothing; two tabs and the phone show the same chats; delete is final everywhere (the purge tombstone makes a write from another tab return 404, and the tab closes that chat). This needed a purge change: before it, deleting a chat that had no summary yet returned success and deleted nothing.
- Memory no longer depends on which device the chat happened on or whether its tab is still open.
- LUM-1015 (regenerate, edit and resend), LUM-1014 (fork, pin, temporary chat), LUM-1013 (steps per answer) and LUM-1017 (attachments) all extend one server-side writer and one ordered message table.
- The LUM-417 "Summarising…" placeholder and its polling are no longer needed.

**Harder / changed**
- Per-tab independent chat sets (ADR 074) are gone.
- A chat that continues after a summary is summarised again after the next quiet period; the summary and its Qdrant point are overwritten by id, and entity counts stay correct only because of the once-per-evidence rule. Any new consumer of `SESSION_ENDED` must tolerate the same session id more than once.
- What you said in a chat reaches memory up to 30 minutes later if you neither start a new chat nor close it, instead of on switch.
- Sharing a chat with the household still needs a summary, so a chat listed straight away may not be shareable yet; opening Share asks for the summary at once.
- The household copy of a shared chat remains the snapshot the owner published; continuing the chat does not update it.
- A client that omits `conversation_id` gets no saved chat, by design (LUM-1014's temporary chat depends on it, and it must also skip the summary).
- Continuing a household-shared chat in a new chat copies the owner's shared summary into the member's own chat, as the continue seed did before. Chats are now kept until deleted, so an un-share by the owner does not reach that copy.
- Old chats that never reached memory before the update stay out of it unless continued, including threads uploaded from an open tab. That keeps the update from putting months of old transcripts into recall without asking.
- Without a summary model for a member (none installed, or privacy mode blocks it), their chats are saved and listed but not summarised and not shareable until one is available.
- Summaries share the one serial batch queue with document ingest, so during a large library ingest memory catches up later than 30 minutes.
- Chats are kept until deleted, and their saved sources keep the paths of the documents they cited even after a document is deleted or un-shared (as the answer text keeps what it quoted). Deleting a member account does not yet remove their chats; member erasure is LUM-188 and must purge chats through `purge_session_memory`.

**Future work must know**
- `web_messages.seq` is the order; a later `parent_message_id` (LUM-1014 branches) is added beside it, not instead of it.
- `POST /session/end` with browser-supplied messages and `POST /conversations/{id}/continue` / `POST /messages` stay for compatibility but are no longer the Lumogis Web path.
- Retention is "kept until deleted". An auto-delete option (LUM-994 Later) must purge through `purge_session_memory` so the summary, entities' evidence, Qdrant point and graph node go too.

## Implementation refinements (recorded during implementation)

- **Order is assigned by a database trigger** (`web_messages_assign_seq`, migration 086), not by each caller: it locks the conversation row and sets `seq = max(seq) + 1`, so the chat route, the legacy `POST /messages`, the open-tab upload and the per-user import all get correct order.
- **The answer row is reserved when the turn starts** (`status 'streaming'`), in the same transaction as the question; the stream's end updates it (`complete` / `stopped` / `error`). A `streaming` row older than 15 minutes reads as `stopped`.
- **The save runs on the response, not in a body generator** (`_SavingStreamingResponse`): a shielded finaliser in `__call__`'s `finally`. Measured on Starlette 1.10 / uvicorn 0.54 with a real socket: Starlette iterates a sync body in a worker thread that a cancel cannot interrupt, so a disconnect while the model is between tokens kept `__call__` (and the finaliser) waiting for the next token. The response therefore iterates the body through an *abandonable* thread call (`anyio.to_thread.run_sync(..., abandon_on_cancel=True)`); the orphaned `next()` finishes on its own and the recorder drops it. This went beyond the plan's design and is pinned by the real-socket test.
- **Seed rule:** the first turn of a chat with no messages saves every message before the question, in order (continued summaries, household-shared chats continued in a new chat).
- **Household-shared chats are read-only** for non-owners; the chat route and `PUT` refuse an id that belongs to another member's chat or any `sessions` row that is not the caller's personal row.
- **Retry back-off:** the sweep skips a chat whose last `chat_summary` job went `dead` in the last 6 hours; an explicit `/summarise` ignores it.
- **Share on a chat with nothing to summarise** (saved before server-side summaries, or only empty/error answers): `/summarise` answers `up_to_date` / `empty`, and Share says what to do (send a new message) instead of waiting. Found in code review; the alternative (summarising on an explicit request) would have let a mere open of an old chat put its transcript into memory, against the no-catch-up decision.
- **Known and accepted:** one legacy-route append to a chat that also has unsummarised chat-route turns marks them summarised (mixed writers); `list_conversations` still answers an empty list on a database error (the pre-existing pattern).

## Revisit conditions

- If household feedback says memory catches up too slowly or the evening load is too high, change `CHAT_SUMMARY_QUIET_MINUTES` (one constant) before adding a setting.
- If a second client (Lumogis Search v1.1 or Desktop) needs live updates while two devices type into the same chat, revisit refetch-on-focus in favour of a push channel (SSE or the existing notification path).
- If the batch queue gains a dedupe key, revisit the 5-minute sweep in favour of one delayed job per chat.
- If chats ever need to work offline (a model on the device), revisit the local-first options.

## Status history
- 2026-11-23: **Finalised by verification** (headless) — implementation confirmed the decision, including the recorded refinement (abandonable body iteration). Proven: full orchestrator suite, the real-Postgres integration lane, the real-socket disconnect test, and the Playwright chat specs including the live-model `chat-saved-live.spec.ts` on a stack built from the branch.
- 2026-11-23: Implementation refinements recorded by implementation (headless, LUM-994).
- 2026-11-23: Draft created in exploration (headless, LUM-994)
- 2026-11-23: Revised during plan review (round 2) — critique R2 (Sonnet 5.5): an empty answer is saved as an error; legacy-route messages count as summarised (open-tab uploads contradicted no-catch-up); no queueing without a summary model; queue shared with ingest; retention of cited paths and of removed members' chats (LUM-188) stated.
- 2026-11-23: Revised during plan review (round 1) — critique (Sonnet 5.5) showed "delete is final everywhere" was false for chats with no summary (purge returned early), and that a background catch-up of old chats would ingest old transcripts into memory without consent. Recorded: the purge fix, the legacy third list arm, the `stale_history` guard, the separate `chat_summary` job kind (rollback safety), no retroactive summaries (headless default; Thomas may choose "last N days" instead), and seed provenance.
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-25: Amended. Everything a chat saves (question, answer, sources, title, thinking, steps, name hints) first loses the characters Postgres refuses: zero characters and lone surrogates. Before, one of them in a cited document or in the answer made both attempts to save the answer fail, and the answer stayed empty (LUM-1188). Whatever writes chat text later must do the same.
