# ADR-398: Sorting and clean-up run at the mail check in both mailbox modes

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-1140
**Amends:** none (ADR-183 describes the sweeps)

## Context
Clean-up jobs, both undos and "apply to existing mail" are only recorded when a person asks for them. The mail check does the work. A mailbox can be read in two modes, each with its own check, and only the one for subject and sender only did that work. On full messages the requests were accepted and never ran.

## Decision
- Every check of a reachable mailbox ends with one organize step and then one clean-up step, in both modes, after the mail cursor is saved.
- On full messages neither step runs when the mailbox can't be reached: they need the same mailbox. The check for subject and sender only still tries them after a failed read, as before.
- Work that was already waiting starts at the first check after the update. The changelog says so.

## Alternatives considered
- **Running the steps in the shared dispatcher:** not chosen; it would also run them after the early returns of the check for subject and sender only, which worked.
- **Holding clean-up back while a mailbox is read for the first time in full:** not chosen. It only matters for a mailbox created on full messages through the API, and no mail is lost.
- **Dropping the waiting work at the update:** not chosen; the person asked for it.

## Consequences
**Easier:** both modes keep the same promises.
**Harder:** nothing known.
**Future work must know:** a new kind of mailbox check has to call `_run_organize_tick` and `_run_cleanup_tick` itself. Work a request only records needs a test through the poll, not only through the service.

## Revisit conditions
- A third mailbox mode, or a scheduler job of its own for this work.

## Tracker linkage
- LUM-1140. Features: LUM-645, LUM-646.

## Testing retrospective
- `test_email_full_ingest_ticks.py`, and one test each in the clean-up and organize suites that use a real Postgres. Three of them fail without the change.
- Not tried against a real mail server.
