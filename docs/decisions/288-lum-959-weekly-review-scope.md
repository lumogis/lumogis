# ADR-288: Weekly review reads sessions through the visibility rule and writes one file per member
**Status:** Finalised
**Created:** 2026-11-24
**Last updated:** 2026-11-24 (finalised by /verify-plan --headless)
**Decided by:** claude-opus-5-5 (/explore --headless LUM-959); finalised by /verify-plan --headless
**Linear:** [LUM-959](https://linear.app/lumogis/issue/LUM-959/p2-weekly-review-reads-every-members-session-summaries-and-members)
**Builds on:** ADR 015 (personal, shared and system memory scopes), ADR 255 (one payload for every `conversations` point)
**Plan:** `.cursor/plans/LUM-959-weekly-review-member-scope.plan.md`
**Exploration:** `.cursor/explorations/LUM-959-weekly_review_scope.md`
**Draft mirror:** `.cursor/adrs/LUM-959-weekly_review_scope.md`

## Context

The built-in `weekly_review` routine runs once per household member. Its signals and entities are read through `visibility.visible_filter` (ADR 015), but its session summaries came from an unfiltered scroll of the whole Qdrant `conversations` collection. That scroll also sorted on a `created_at` payload key that no writer sets (ADR 255 payload contract), so the "5 most recent" were arbitrary and could include other members' personal summaries. The output file `outbox/weekly_review_<date>.json` carried no owner, so members overwrote each other's reviews. No member-facing surface reads the file yet, and the prose model is on-box only (ADR 241 `local_only`), so the exposure is latent. Any future reader (for example LUM-174) would have made it real.

## Decision

`_run_weekly_review(user_id=…)` reads its sessions with `services.memory.recent_sessions(limit=5, user_id=user_id)`: Postgres `sessions`, `visible_filter`, `ORDER BY updated_at DESC`. That is the same rule and helper used by MCP `memory.get_recent` and the v1 memory route. The review is written to a per-member folder, `outbox/<user_id>/weekly_review_<date>.json`, after the id is checked to be a single path component and the resolved path is confirmed to sit inside the outbox. `inbox_digest` stays flat: the inbox is household-wide, so its content is identical for every member.

## Alternatives Considered

- **Filter and order the Qdrant scroll:** rejected. It needs an adapter change, a new payload key across every `conversations` writer, a datetime payload index and a backfill, to duplicate a read that the canonical Postgres table already answers.
- **Scroll with `user_id=me`:** rejected. It drops shared and system summaries and stays unordered.
- **Postgres row-level security:** rejected. A household-wide architectural change, out of proportion to one call site.
- **User id in the filename, or a timestamp suffix:** rejected in favour of a per-member folder. A folder gives readers and erasure (LUM-188) one place to look, and a timestamp leaves files with no owner.

Full detail: `.cursor/explorations/LUM-959-weekly_review_scope.md`.

## Consequences

- The weekly review follows one scope rule for all three of its inputs. Members with `allows_shared=false` no longer see shared summaries there (LUM-577 parity).
- "Recent" means `sessions.updated_at`, which a trigger maintains and an index covers (migration 024).
- Capture notes and audio memos, which the old scroll included by accident, are no longer in the review. They come back only through a deliberate, visibility-filtered read.
- A member's own shared copy of a session can appear next to the personal original, the same as in the other `recent_sessions` callers.
- Old flat `weekly_review_*.json` files are left in place. Nothing reads them.
- Future readers of routine output (LUM-174) and member erasure (LUM-188) use `outbox/<user_id>/`.
- The path guard is resolve-then-write, not `O_NOFOLLOW`. A symlink swapped in after the check, or planted at the file name itself, would be followed. Only someone who can write into the host's `ai-workspace/outbox/` can do that, and that person can already read every file there.

## Implementation notes

- `routines._user_outbox(user_id)` reuses `services.media_storage._reject_unsafe_path_component`, adds a backslash refusal, and refuses a resolved folder that equals the outbox or sits outside it (a symlinked member folder). It runs first in `_run_weekly_review`, so an unsafe id fails before any read or model call; `run_routine` reports it as a failed run and does not record a run or an audit row.
- Each `recent_sessions` entry in the review is `{session_id, summary, topics, scope, updated_at}`. The old `created_at` key, which was always null, is gone. The old file's `session_id` held the Qdrant point id, not the session id.
- Proof: `test_weekly_review_shows_each_member_only_what_they_may_see` in `orchestrator/tests/integration/test_memory_scope_isolation_live.py` (live Postgres and Qdrant, tier 2). With the old scroll restored it fails on Bob's review containing Alice's private summary. Wiring, file paths and the path guard: `orchestrator/tests/test_routines_weekly_review.py`.

## Revisit conditions

- If `inbox_digest` (or any other per-member routine) starts producing per-member content, it moves to `outbox/<user_id>/` under the same path guard.
- If a member-facing surface starts showing the weekly review, decide whether a member's own shared copies are deduplicated, and do it in `recent_sessions` so all callers agree.
- If notes or audio memos are wanted in the review, add visibility-filtered reads for them. Do not go back to the Qdrant collection scroll.
- If `visibility.py` is ever backed by database-enforced row-level security, this call site inherits it with no change.

## Status history
- 2026-11-24: Draft created by /explore
- 2026-11-24: Finalised by /verify-plan --headless — implementation confirmed the decision; resolve-then-write residue moved from the plan into Consequences; implementation notes added.
