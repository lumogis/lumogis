# ADR-336: A member's routine approval survives a Core restart

**Status:** Finalised
**Created:** 2026-12-13
**Last updated:** 2026-12-13
**Decided by:** exploration (claude-opus-5-5); revised in plan review, round 1
**Finalised by:** verification 2026-12-13 (claude-opus-5-5)

**Linear:** LUM-1028

## Context

Built-in routines (`weekly_review`, `inbox_digest`) are registered for every member at each Core start by an upsert into the `routines` table. The upsert refreshed every column from the code-side spec, including `approved_at`. The weekly-review spec has no approval, so each start wrote NULL over a member's explicit approval and the Sunday run stopped. The registration also scheduled from the code-side spec, not from the stored row, so the routine would not have been scheduled even if the approval had been kept. Routine approval is a member's consent record. The fix must keep it, must not let it authorise something the member never agreed to, and must keep refreshing the code-owned fields (description, schedule, steps).

## Decision

On re-registration, a stored approval is kept (`COALESCE(stored, incoming)`) unless the routine has newly become approval-required. In that case the incoming value is written, which is NULL, and the member must opt in again. The upsert returns the stored approval (`RETURNING approved_at`), and the routine is scheduled from that value rather than from the code-side spec. Description, schedule, steps, `requires_approval` and `enabled` stay code-owned and refreshed on every start. Approval is member-owned.

An approval is for the routine's name and stated purpose, not for its code. A release that widens what an approval-required built-in reads or sends gives it a new name, so every member starts at "not approved". Approving a routine the member has no row for is refused (not found) instead of reported as approved.

Scheduling a routine first removes any existing job for it, so after every registration or approval the job exists only if the routine is enabled, approved (or not approval-required), has a valid five-field cron, and the scheduler is running.

## Alternatives Considered

- **Plain `COALESCE` without the guard:** a built-in that starts requiring approval would keep an old auto-approval and run without the member's opt-in.
- **Leave `approved_at` out of the update:** a revoked auto-approved routine would be listed as not approved while it still runs.
- **Insert-only seeding (`DO NOTHING`):** would freeze description and schedule changes that existing rows need.
- **Persistent scheduler job store:** treats the lost job rather than the overwritten approval, and adds a second source of truth.
- **A read of the stored row before the upsert:** opens a race window between the read and the write; `RETURNING` gives the same value in one statement.
- **A code-owned approval version, cleared when it changes:** would re-ask members when a built-in's scope changes without a rename. Rejected for now: no built-in has changed scope under a kept approval, and a rename gives the same re-ask with no schema change.

## Consequences

- Easier: approvals given over the API persist across restarts and updates. Future user-defined routines registered through the same function inherit the rule.
- A routine that changes from auto-approved to approval-required asks every member again, by construction.
- A routine that changes from approval-required to auto-approved keeps the stored approval. Approval no longer gates it, so this is harmless.
- Revoking an auto-approved routine still lasts only until the next start, as before. Approval does not gate auto-approved routines. A real "pause" needs its own state.
- `enabled` is still refreshed from code on every start. That is harmless while nothing sets it to false, but whoever adds a writer must make it member-owned the same way.
- Callers must pass `approved_at=None` with `requires_approval=True`; approval comes only from `approve_routine`. If the store returns no row, an approval-required spec is treated as not approved.
- Proof lives in the real-Postgres test lane (`orchestrator/tests/integration/test_routines_approval_restart_live.py`), because the rule is in SQL.
- An approval now crosses releases. Before, every restart cleared it by accident, so each release re-asked. Members who approved before this change approve once more after it.
- Routine rows and jobs are still created only at start: a member added later is told "not found" until the next start, and a re-enabled member has no job until then.
- No schema change and no migration. Rolling back the code is safe: the old code would overwrite approvals again at the next start.

## Revisit conditions

- A routines UI or API lets members pause or disable routines (`enabled = false`, or a pause for auto-approved routines): extend the member-owned set and this rule.
- Routine scheduling moves out of the API process (LUM-360): the new process must register with the same carry-over and consent rule, and schedule from the stored row.
- User-defined routines (LUM-145 / LUM-142) can change their own `requires_approval`: decide whether a member's own change also clears approval.
- A built-in's scope must widen and a rename is not acceptable: add the approval version above.
- Members are added, disabled or re-enabled often enough that waiting for the next start matters: register and unschedule routines on those events.

## Implementation notes

- `orchestrator/services/routines.py`: `_REGISTER_ROUTINE_SQL` holds the upsert and, in the comment above it, the ownership rule, what an approval covers, the caller contract, the auto-approved limitation and the `enabled` note. `register_routine` runs it through `fetch_one` and schedules from the returned `approved_at`. `_maybe_schedule` removes any job before its early returns. `approve_routine` uses `UPDATE … RETURNING name` and returns `False` when no row matched, so `POST /routines/{name}/approve` answers its existing 404.
- In a `DO UPDATE SET` expression, `routines.requires_approval` is the existing row's value even though the same statement also sets it; the guard relies on that.

## Status history
- 2026-12-13: Drafted in exploration.
- 2026-12-13: Revised in plan review, round 1: approval covers the routine's name and purpose (rename to re-ask), approval-version alternative recorded, approve without a row is refused, start-only registration recorded.
- 2026-12-13: Finalised by verification. The implementation confirmed the decision; the job reconcile in scheduling and the approval-required to auto-approved case are now stated in the Decision and Consequences.
