# ADR-296: Personal instructions used in every chat
**Status:** Finalised
**Created:** 2026-11-25
**Last updated:** 2026-11-25 (finalised by /verify-plan --headless)
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1018); figures revised in /review-plan --arbitrate R1; finalised by /verify-plan --headless
**Linear:** [LUM-1018](https://linear.app/lumogis/issue/LUM-1018/tell-lumogis-about-yourself-and-how-to-answer-personal-instructions)
**Extends:** ADR 282 (the per-request system text gains a member block before the looked-up note). ADR 039 unchanged.
**Plan:** `.cursor/plans/LUM-1018-personal-instructions.plan.md`
**Exploration:** `.cursor/explorations/LUM-1018-personal_instructions.md`
**Draft mirror:** `.cursor/adrs/LUM-1018-personal_instructions.md`

## Context

Members want to tell Lumogis once about themselves and how they like answers, as ChatGPT, Claude and Open WebUI allow. Since ADR 282 the system prompt is per request: `loop._compose_system(use_tools, system_note)`. The note exists only when something was looked up, so it cannot carry text needed on every turn. The default model is `llama3.2:3b` on a 6144-token plan, the system slot is 10 % and already holds about 380 tokens, and nothing trims it. ADR 039 keeps looked-up third-party text out of the system channel. Members' data must stay personal, be exported, and go with the account. Auth-off installs run with an empty `users` table.

## Decision

Each member has one row in a new table `member_instructions` (migration 092: `user_id` PK, `about_you`, `answer_style`, each at most **1,000 characters**, `enabled`, `updated_at`; no FK to `users`). Only the member reads or writes it, through `GET` / `PUT /api/v1/me/instructions`. No other member, MCP tool, LLM tool, capability or admin household view touches it. Like every personal table it is in the member's data download, including an admin's download on their behalf, and the Settings copy says so.

On every Lumogis Web chat turn (plain, document and attachment chat), when the row is enabled and not empty, `services/member_instructions.py` builds a block. The block frames the text as the person's own preferences, followed unless they conflict with Lumogis's rules or the person asks otherwise in the chat, and wraps it in `<member_preferences>` with wrapper literals neutralised (`neutralize_wrapper_breakout_literals`). The route joins it **before** ADR 282's note and passes the result as `system_note`, so the order in the one system string is: base prompt → member block → looked-up note. Its estimated tokens are taken off the history share (like LUM-1017's `image_tokens`), not the system slot.

The row is in `_USER_EXPORT_TABLES` (exported and restored), in the default-user remap list, and deleted by `delete_user`. Privacy mode is unchanged: the instructions go with the chat to whichever model privacy mode allows, and the Settings page says so. Lumogis Web shows a hint near the composer while they are active.

## Alternatives Considered

- **A user-role preamble before the question.** Not chosen: the model reads it as something the person just said (the LUM-1006 failure) and it contradicts the "the person did not write this" block. Kept as a revisit option.
- **Pinned memories found by retrieval.** Not chosen: not every chat, and the wrong channel for "how to answer".
- **A PERSONA.md / SOUL.md file (LUM-233, LUM-386).** Not chosen: one per install, not per member.
- **A per-model prompt (Ollama `SYSTEM`).** Not chosen: per model and household-wide.
- **A second system message.** Ruled out: Llama 3.x templates take only the first.

Full detail: `.cursor/explorations/LUM-1018-personal_instructions.md`.

## Consequences

- **Easier:** members steer tone, length, units and context once. Later layers (household policy LUM-148, personas) have a fixed place: between the base prompt and the member block.
- **Trust:** member text sits at system level, but only in that member's own chat, and the author is the signed-in member. Ask/Do, hard limits, privacy mode and scope filters are enforced in code, so the text cannot unlock anything. The looked-up note stays last.
- **Harder:** every turn with full instructions carries about 590 more system tokens (up to ~760 for CJK text), taken from the history share: about 17 % of it at the 6144 Ollama default, 25 % at 4096, half at the 2048 fallback; long chats keep less history for that member. `truncate_messages` always keeps the first and last two messages, so very large messages can still overshoot, as before. Cloud prompt caching still covers only the base prefix.
- **Limits:** the 3B model follows simple style rules most of the time, strict ones ("one sentence") not always. This is measured with `scripts/eval/chat_injection_eval.py`, not tested in CI.
- **Not covered:** legacy `/v1/chat/completions`, background tasks (email drafts, weekly review, summaries), MCP. Routes opt in explicitly, so a future speaker endpoint (LUM-907) gets nothing personal unless it chooses to.
- **Tests must pin:** per-member isolation; the block present on every chat branch and absent when off or empty; the order base → block → note; neutralised wrapper literals; the 1,000-character refusal; history reduced by the block's tokens; export, import and deletion of the row; no text in logs.

## Revisit conditions

- The eval row shows `llama3.2:3b` (or the LUM-1008 default) following the preferences clearly better as a user-level preamble than as system text. Then try Option 2 for local models only.
- LUM-1008 picks a default model whose chat template drops or reorders system text.
- A household policy (LUM-148) or personas (LUM-203) ship. Then re-check the order and that member text yields to household rules.
- The block plus note no longer fits the 4096 test budget, or members hit the 1,000-character limit often (support reports). Then reconsider the limit together with the context budget.
- A tool or capability can write per-user settings. Then re-check that nothing but the member's own `/me` route can write this row.

## Implementation notes (verify-plan, 2026-11-25)

Implementation matches the decision. Four additions beyond the plan, intent preserved:

- **Lone surrogate stays a 422.** The Pydantic validator alone was not enough: FastAPI's default 422 body echoes the un-encodable `input` and fails to encode, so the request became a 500. `main.py` now wraps the default `RequestValidationError` handler and, only when that encoding fails, drops `input` and `ctx` from the error body (every other 422 is unchanged). Pinned by `test_put_lone_surrogate_refused`.
- **A busy pool on `PUT` is 503.** `PoolExhaustedError` is re-raised to the app-wide LUM-816 handler instead of being reported as `member_instructions_update_failed` (`test_put_pool_exhausted_is_503_not_500`).
- **Per-row savepoint in the per-user import.** The live test I5 found that a row refused by a CHECK inside the import transaction poisoned it, so the import answered 201 but rolled back the new member too (pre-existing, every table). `user_export._insert_rows_for_table` now runs each row inside `meta.savepoint()` (no-op outside a transaction; fakes without it run the bare statement). Pinned by `test_import_skips_a_refused_row_inside_its_own_savepoint` and `test_i5_oversize_archive_row_is_skipped_and_the_import_survives`.
- **Copy says "your Lumogis Web chats"**, not "all your chats", because only the Lumogis Web chat route adds the block.

Not measured yet: the `member` group in `scripts/eval/chat_injection_eval.py` (M-on / M-off) was not run, because the dev Ollama had no model. The Limits consequence above stands unmeasured.

## Status history
- 2026-11-25: Draft created by /explore (headless, LUM-1018)
- 2026-11-25: Figures and visibility wording updated during /review-plan --arbitrate R1 (token cost from the plan's per-part estimate; admin export on behalf named). Decision unchanged; status stays Draft.
- 2026-11-25: Finalised by /verify-plan — implementation confirmed decision (with the four additions in Implementation notes)
