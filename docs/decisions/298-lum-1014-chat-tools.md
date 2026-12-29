# ADR-298: Chat tools — message tree, fork, export, pin and temporary chat
**Status:** Finalised
**Created:** 2026-11-25
**Last updated:** 2026-12-27 (amended)
**Decided by:** claude-opus-5-5 (exploration (LUM-1014)); revised in plan review (round 1); finalised by verification
**Linear:** LUM-1014
**Builds on:** ADR 281 (chats saved on the server), ADR 287 (chat basics, `replaces_message_id`), ADR 291 (chat attachments), ADR 297 (thinking and steps), ADR 242 (sign-out wipe)

## Context

Lumogis Web saves chats on the server through one writer (`begin_turn` / `finish_turn`) with a per-chat `seq` (ADR 281). Regenerate, edit and Retry are one operation, `replaces_message_id`, which deleted the named question and everything after it (ADR 287).

Households want what ChatGPT and Claude offer:
- edits that keep both versions, with arrows to switch;
- fork from any answer;
- export;
- pinned chats;
- a temporary chat that is not kept or learned from.

Constraints:
- ADR 281 reserved `parent_message_id` beside `seq`, and "no `conversation_id` = not saved".
- The summary job counted rows by `seq`.
- Earlier chat attachments were read from every row of the chat.
- Thinking is display data that must never reach memory (ADR 297).
- Sign-out must wipe client state (ADR 242).

## Decision

**Messages form a tree beside `seq`** (migration 094):
- `web_messages.parent_message_id` is backfilled to the previous row by `seq`.
- `web_conversations.current_leaf_id` is the shown branch. It is kept on the server, so every device shows the same one.
- The parent FK is composite, `(conversation_id, parent_message_id)` (with a unique index on `(conversation_id, message_id)`), so a parent is always in the same chat and a cascade never crosses chats.
- A `NULL` parent is a **root**. A chat may have several roots (sibling first questions).
- `current_leaf_id` has no FK. A `NULL` or dangling leaf reads as "latest by `seq`".
- `seq` stays insert order and the uniqueness key. The reading order of a chat is the path from the shown leaf to a root (`services.conversations.shown_path`).

**Triggers keep the tree for every writer**, as ADR 281 does for `seq`:
- `web_messages_parent` (BEFORE INSERT, named to sort before `web_messages_seq`): a row inserted with neither a parent nor a `seq` (the chat route, the legacy append, an older Core after a rollback) becomes a child of the shown leaf. A writer that numbers its rows (the account import) names their parents.
- The insert bookkeeping trigger moves the leaf when the new row is a child of it.
- The delete bookkeeping trigger repairs a deleted leaf (latest remaining row) and keeps `summarised_through_seq` at or below the highest remaining `seq`, because `seq` values are reused after a trailing delete.
- Writers that rely on the default parent insert one row per statement: AFTER ROW triggers move the leaf only at statement end.

**A replace adds a sibling** instead of deleting (ADR 287 step 4c changes):
- The new question gets the target's parent. When that parent is `NULL`, the new question is a root sibling.
- One exception is still deleted: a question whose only answer is empty. Empty means `error` or `stopped`, blank (or the "The model returned no content." placeholder), no write step that ran, and no follow-up.
- Earlier versions are kept until the whole chat is deleted. Deleting the chat remains the complete exit.
- The stale check (step 4a) compares with the shown leaf. The target must be a user row on the shown path, else 404 `message_not_found`.
- Attachment ids re-sent with a replace are **copied** onto the new question (`chat_attachments.copy_bound_rows`, column list derived from `_COLS`), so both versions keep their chips.

**Branch switch:**
- `POST /conversations/{id}/branch` moves the leaf to the **newest** message under the chosen version. There is no per-group "last viewed" memory.
- The switch lowers `summarised_through_seq` to the chosen version's parent, so the next summary run re-extracts the chosen branch.
- It refuses with 409 `answer_in_progress` while the shown answer is still being written.

**Every reader of a chat reads the shown path.** That covers:
- the chat detail, whose messages carry `siblings` / `siblings_differ`;
- the summary transcript, where "new" is tracked by `summarised_through_seq`, not a row count;
- earlier-attachment context;
- the continue seed;
- export.

`orchestrator/tests/test_web_messages_access_allowlist.py` fails on any new file that reads or writes `web_messages` without a reviewed reason.

**Fork** (`POST /conversations/{id}/fork`, 201):
- It copies the named answer and its own ancestors into a new chat owned by the same member. The answer may be on a version other than the shown one.
- The copy carries `thinking`, `steps`, sources and attachment rows. It does **not** carry `action_proposal_id`, because one proposal must not show its approval card in two chats.
- The copy counts as already summarised, until its original is deleted: then it is summarised again, so what was learned from the copied part stays (ADR 412).
- A user or system row is refused with 422 `fork_needs_answer`.
- A never-filed attachment file is shared by path. Purge and the 24 h sweep unlink it only when no other row names it. Purge takes the chat row lock first, so it serialises with a fork in progress.

**Export** is built in the browser from the shown path, as Markdown or plain text. Sources appear by display name. Thinking, steps, snippets, ids and paths are never included.

**Pin:**
- Pinning sets `web_conversations.pinned_at` through `PUT /conversations/{id}`, and pinned chats are listed in a separate `pinned` array on the first page.
- The cap of **50** is enforced at write time under a member-level advisory lock (409 `too_many_pinned`). The list shows up to 200, so a pin over the cap stays visible.

**A temporary chat** (`/chat/temporary`):
- It sends no `conversation_id`. Its request body is exactly `model`, `messages`, `stream`.
- It keeps its thread in React state inside the chat page only, with its own turn model (`useTemporaryChat`). Core gives an unsaved turn no ids, so the saved chat's turn handling cannot carry it.
- The page remounts by route key (`temporary` / `saved`) and is unmounted on sign-out, so it needs no step in the sign-out wipe list.
- It offers no fork, pin, share or attachments and says so in a banner. It still reads existing memory and personal instructions.

## Alternatives Considered

- **Per-row active flag:** every branch switch rewrites many rows.
- **Version groups:** cannot express an edit inside a branch.
- **Every edit forks a new chat (ChatGPT 2026):** drops the arrows the issue asks for.
- **Shown branch kept in the browser:** devices disagree, and the stale guard refuses the other device's turns.
- **Sibling answers via an assistant-row primitive:** ADR 287 forbids naming an assistant row.
- **Fork by reference:** breaks delete cascade, purge, member erasure and per-chat `seq`.
- **Fork through the browser seed:** loses thinking, steps, sources and attachments.
- **Server export endpoint:** one more exit for a transcript that is already loaded.
- **Temporary chat saved with a flag:** the transcript lands on disk and in backups.
- **Single-column self-FK on the parent:** lets a parent live in another chat (a partly colliding import), and its cascade would cross chats and members.
- **Bumping the account-export `format_version`:** an older Core would refuse the whole archive instead of skipping only the chat rows, as it already does for the 089 and 093 columns.

## Consequences

**Easier**
- Edit, regenerate and Retry lose nothing except an empty failed answer. Switching back to a version shows the newest message under it.
- One shown-path helper serves the summary, attachments, seeds and any future transcript reader.
- Fork and export carry everything LUM-1013 and LUM-1017 added.

**Harder / changed**
- Every reader of `web_messages` must use the shown path; reading by `seq` alone interleaves branches. LUM-594 must publish the shown path and drop thinking and steps.
- Memory follows the shown branch at the next summary. Names extracted from an abandoned branch stay in memory, as for replaced answers before.
- A branch switch alone triggers no summary run. The next turn does, and it re-extracts the chosen branch. Repeated names raise `mention_count`; they never duplicate entities.
- **Retention changes:** an edited or regenerated version is no longer deleted. It stays in the database, the account export and behind the arrows until the chat is deleted. Deleting a single version is not offered (it would leave that version's summary and extracted names behind).
- Account exports from this version import into this version or later. An older Core skips their chat rows.
- Never-filed attachment files can be named by more than one chat.
- A temporary chat is lost on reload, by design. Actions it triggers (Ask/Do) still happen and are recorded as actions.
- **Rollback:** an older Core keeps appending correctly through the triggers. It reads a chat with more than one version interleaved, and its replace deletes every row with `seq` ≥ the target, as before. Rolling forward restores the view. `docs/deployment/upgrading.md` says so.

**Future work must know**
- `seq` is insert order, not the reading order of a branch. Use the shown path.
- A writer that names `seq` must also name `parent_message_id`. To start a root sibling, set `current_leaf_id` to `NULL` first, in the same transaction.
- A temporary chat has no server id. Anything that needs one (attachments, share, fork, pin) is unavailable in it.
- `/chat/temporary` and `/chat/:id` render `ChatPage` under different React keys; a new route that renders `ChatPage` must choose its key deliberately.

## Implementation notes (verification 2026-11-25)

- **Empty-answer rule:** the code keeps an empty answer only when a step is `write` **and** `ran`. An empty answer that ran only a read-only tool is deleted on replace, so read-only lookups do not pile up empty versions. The "The model returned no content." placeholder counts as blank.
- **Pin cap:** the count covers saved chats only (`message_count > 0`). A pinned chat emptied by an older Core's delete is neither listed nor unpinnable, so it does not hold a place.
- **Rollback, proved once at verify:** the previous Core code (`d05dd0b9`) ran against a 094 database on real Postgres. A linear chat read and appended as before. A chat with two versions read interleaved. After rolling forward, both read their shown paths, and every row the old code wrote had a parent. The run used the code, not the published image.
- **Web:** the plan's `ChatPage.branches` / `ChatPage.temporary` suites live as two `describe` blocks in `ChatPage.test.tsx`. The "Temporary chat" button sits in the chat page's list header, not in `ConversationSidebar`. The write-step confirm treats a step whose `ran` is missing as ran, which matches Core's `MessageStep.ran` default.

## Revisit conditions

- Chats grow to thousands of rows and the Python path walk shows in profiles: move it to a recursive CTE (note at `shown_path`).
- Households ask to keep a temporary chat after all: add "Save this chat", which uploads the in-memory thread through the normal writer.
- Households ask for temporary chats that also ignore memory: add a read-skip switch.
- LUM-594 ships a transcript publish: confirm it reads the shown path and drops thinking.

## Status history
- 2026-11-25: Draft created in exploration (headless, LUM-1014)
- 2026-11-25: Revised during plan review (round 1) — NULL parent = root and trigger-kept tree (the original text said "previous by `seq`"); composite parent FK; the temporary chat is not a wipe-list step and has its own turn model; "continues where you left" corrected to "newest message under a version"; retention change recorded; empty stopped answers are deleted like empty errors; a branch switch re-extracts the chosen branch.
- 2026-11-25: Finalised by verification — implementation confirmed the decision. Corrected: fork copies the named answer's own ancestors (not the shown path); readers listed as detail, transcript, attachment context, continue seed and export (share is LUM-594); added the empty-answer rule as built, attachment copies on replace, the purge lock, the pin cap at write and the rollback evidence.
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-25: Amended. In a temporary chat a model error is a failed answer: its sentence is never the answer's text and never sent back as history, and a failed edit or regenerate without answer text puts the earlier messages back, unless a write step already ran (LUM-1188). The same day: Stop before any answer text keeps the turn too when a write step ran.
- 2026-12-27: Amended. A temporary chat also keeps a turn whose action was announced and never reported back (Stop, a timeout or a lost connection while it ran), with the note that an action may already have run. A model error on a turn that stays shows once, on the turn (LUM-1191).
