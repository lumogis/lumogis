# ADR-315: An answer Core is still writing stays live, however long it runs (LUM-1050)

**Status:** Finalised
**Created:** 2026-12-07
**Last updated:** 2026-12-07
**Decided by:** exploration (headless), planning and plan review (LUM-1050)
**Finalised by:** verification 2026-12-07 (claude-opus-5-5)
**Linear:** LUM-1050
**Amends:** [ADR 281](281-lum-994-chats-saved-on-server.md) (chats saved on the server): its sentence "A `streaming` row older than 15 minutes reads as `stopped`" now holds only for an answer no process is writing
**Relates:** LUM-832 (Core runs one process only)

## Context

Chat answers are reserved as a `streaming` row before the model runs (LUM-994, ADR 281). Two rules decided whether that row is still being written: the in-memory set `_LIVE_ANSWERS` in `orchestrator/services/conversations.py` (ids this process is writing; added by `begin_turn`, removed by `finish_turn`), and an age rule, `_effective_status`, that reads any `streaming` row older than 15 minutes as `stopped` so a crash or a lost finaliser does not leave an answer "in progress" for ever. `_is_live_answer` applied the age rule first. An answer that really streamed longer than 15 minutes (a tool loop on local Ollama on a slow machine) stopped being live: Edit/Retry from another device deleted the question and, by cascade, the answer still being written; `switch_branch`, `fork_conversation` and rating skipped their guard too (LUM-1050, shipped in 0.15.0). The two summary readers carried their own copies of the age rule. Core runs one process only (LUM-832), so the in-memory set is an exact record of what is being written.

## Decision

`_LIVE_ANSWERS` is the authority for "live", read through one helper, `_answer_is_being_written(message_id)`.

- `_effective_status` returns `streaming` for a `streaming` row whose id is in `_LIVE_ANSWERS`, whatever its age. The 15-minute rule applies only to rows no process is writing. A row whose raw status is already final reads as that status even while its id is still in the set.
- `_is_live_answer` checks the raw `status` plus membership, and `_is_empty_failed_answer` never treats an answer in the set as deletable.
- Every device therefore reads a long answer as `streaming` until it ends, and Edit/Retry, branch switch, fork and rating return 409 `answer_in_progress` while it is written.
- The summary readers that decide what is settled (`load_transcript_for_summary`, `queue_chat_summary`) use `_effective_status`, so a chat is not summarised while an answer in it is being written. `sweep_quiet_chats` keeps its age-only SQL pre-filter; `queue_chat_summary` re-checks each candidate and stays the authority.
- `finish_turn` logs the ids (never content) at `info` when its update matches no row.
- In `routes/api_v1/chat.py` nothing that can raise sits between `begin_turn` and the code that calls `finish_turn`: the source references are built before the turn begins, and the non-stream branch saves the answer straight after `ask()`, before building the response.
- The 15-minute threshold itself is unchanged.

## Alternatives Considered

- **Fix only `_is_live_answer` and `_is_empty_failed_answer`:** correct, but other devices would still show a live answer as `stopped` with a Retry that always returns 409.
- **Database lease / heartbeat column:** a migration and periodic writes, and a lease that can lapse on a slow model; it solves a multi-process problem Core forbids.
- **Postgres advisory lock per answer:** pins a pooled connection per long answer.
- **Drop the age rule and reset orphans at boot:** does not cover a finaliser that fails while the process lives on; changes the threshold.
- **Raise the threshold:** moves the cliff instead of removing it.

## Consequences

- Easier: one rule in one function decides liveness for every reader and guard; a new caller cannot repeat the bug.
- User-visible: other devices show a long answer as being written (and keep refreshing) instead of a false "stopped".
- Harder: an id that entered `_LIVE_ANSWERS` and never left would block edits on that chat until Core restarts, not for 15 minutes, and its summary would stay `pending`. The invariant "every `begin_turn` reaches `finish_turn`" must hold; the places that guarantee it are listed beside `_LIVE_ANSWERS`.
- Summary paths: a summary waits for a live long answer instead of counting it as a settled blank (which would have left the finished answer out of memory for good). A chat with such an answer, once past 15 minutes, holds one `LIMIT` slot in each sweep until the answer ends.
- Known limit, unchanged by this decision: only a replace refuses a live answer. A plain follow-up sent after one moves the shown leaf past it; branch switch is then allowed, and a fork of a later answer copies the unfinished one as `stopped` (NOTE at `begin_turn` step 4).
- `ConversationMessage.status` semantics: `streaming` means "Core is writing it, or it started less than 15 minutes ago". Clients must not assume `streaming` ends within 15 minutes.
- Future chunks: liveness stays process-local. A multi-process Core must move it to the database first.

## Revisit conditions

- Core allows more than one process (LUM-832's boot refusal lifted): move liveness to Postgres (lease column).
- A path is added that reserves an answer row without going through `begin_turn`/`finish_turn` (for example a background or resumable generation that outlives the HTTP response).
- A leaked `_LIVE_ANSWERS` id is ever observed (a 409 on a chat with no stream running): add a ceiling or a boot-time reset.

## Implementation

- `orchestrator/services/conversations.py`: `_answer_is_being_written`, `_effective_status`, `_is_live_answer`, `_is_empty_failed_answer`, `_finish_turn` (no-match log), `queue_chat_summary`, `load_transcript_for_summary`; comments at `_STREAMING_STALE_AFTER` and `_LIVE_ANSWERS`.
- `orchestrator/routes/api_v1/chat.py`: source references built before `begin_turn`; non-stream save moved above the response build.
- Tests: `orchestrator/tests/test_chat_tree.py` (pure predicate test and scratch-Postgres guards, readers and log), `orchestrator/tests/test_chat_saved_turns.py` (route save order), `orchestrator/tests/integration/test_chat_saved_live.py` (orphan tests and live counterparts).

## Status history

- 2026-12-07: Draft created in exploration
- 2026-12-07: Revised during plan review — summary readers use the live-aware status (were: age rule + in-code note); non-stream route saves before building the response. The core decision (variant B) is unchanged.
- 2026-12-07: Finalised by verification — implementation confirmed the decision. Implementation also builds the source references before `begin_turn` (the plan had them inside the `finish` partial after it), which makes the "nothing that can raise after `begin_turn`" invariant hold in both route branches.
- 2026-12-07: References reworded for the public tree (no change to the decision).
