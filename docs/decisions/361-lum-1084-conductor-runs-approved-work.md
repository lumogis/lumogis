# ADR-361: The conductor runs approved work on the existing pipeline

**Status:** Finalised
**Created:** 2026-12-13
**Last updated:** 2026-12-19
**Decided by:** exploration (claude-opus-5-5), on Thomas's decision of 2026-12-13; revised in plan review (round 1)
**Finalised by:** verification 2026-12-19 (claude-opus-5-5)
**Linear:** LUM-1084 (exploration LUM-1078)

## Context

The headless development pipeline ran a whole cycle in cycle 4: it started each approved ticket, ran the four steps, merged each verified run into the local cycle branch behind the full test gate and moved the issue to In Review. Two things then stopped it. A global events-off switch, set after an unasked start, blocked approved starts as well. And Thomas could not watch the run in the chat he reads. A first draft had the conductor (the long-lived maintainer chat session that reports pipeline events) run the steps itself as workers. Thomas chose to keep the pipeline and have the conductor manage it.

## Decision

The conductor starts and reports on the existing pipeline. It does not run pipeline steps. Thomas approves in the conductor chat in one of two modes, both recorded in the cycle's approval record that the event step already reads. "Run LUM-x" approves one ticket: it starts even when it is not first in line, and the mode ends with its summary. "Run cycle N" approves every ticket of the cycle. Each next ticket starts without a question. A 5-hour usage limit pauses the run, and the weekly limit, the end of the cycle or "stop" ends it. Events-off now means "nothing unapproved moves": every event caller asks one function whether the ticket is in approved scope. Questions and approvals go only through the conductor chat; the issue tracker carries a summary of each finished ticket as a record, never a question. The agent guard refuses the approval commands to subagents, worker sessions and the pipeline's own step sessions, and refuses direct writes to the approval record. A 5-hour pause resumes by itself at the reset; the end of the cycle ends the mode. The conductor reports every run step, merge and summary from its feed, and pushes only when Thomas is needed. Nothing is pushed, and Done stays at the cycle review.

## Alternatives Considered

- Conductor workers run the four steps and a ticket-bound launcher merges: dropped by Thomas in favour of the proven pipeline.
- Delete the events-off switch: a hand run's exit event would then merge, retry and sync without approval.
- Let the conductor run the event step directly: it needs the tracker's API key in the conductor's shell, and the approval poll already starts the step with the key out of reach.
- Push the cycle branch or update the tracker from the conductor: two written rules would change, and a ticket would be marked Done before it reaches `dev`.

## Consequences

- **Easier:** one chat word runs a ticket or a cycle, and every step shows up in the chat.
- **Unchanged:** `dev`, `main`, pushes and the tracker's Done state stay Thomas's. No model session holds the tracker's API key. The merge gate is the same.
- **Closed:** a subagent, a worker session or a pipeline step session can no longer approve or start work. The guard is a tripwire for the sessions it knows, not a wall: a session outside it (one of Thomas's own) could still write the record.
- **Dropped:** approving through a reply or reaction on the issue tracker. There is no second channel to cross-check a chat approval.
- **New duty:** each event caller must use the single scope check. A caller that reads the events-off switch directly would block approved work again, or let unapproved work through.
- **Fixed on the way:** every brief that confirms a cycle counts, not only the first.
- **Cost:** the estimate was about 20 conductor wakes per ticket. Measured: the first one-ticket run's conductor session cost about USD 3, and cycle 5 (20 tickets) took about 16 wakes per ticket.

## Implementation notes (verification, 2026-12-19)

The implementation matches the decision. Three points are recorded:

- **Reads stay open.** The approval command's read-only words (`status`, `inbox`, `wait-inbox`) are allowed for every session, including step sessions; only the commands that record or poll are refused. A guard denylist on the writing subcommands could be bypassed through launchers and variables, so the guard allowlists the read words instead.
- **The first live one-ticket run (LUM-1028, 2026-12-13) found four gaps**, fixed the same day: approvals are recorded only for the tracker's active cycle (the one the pipeline reads); a cycle-wide escalation can wait under a cycle key; the conductor says "started" only when a run really starts; and it writes two sentences when each step and each run finishes.
- **`touch` counts as a write** to the approval record and its lock (found in verification). An empty lock file reads as held for 5 s, long enough to make an approval write give up.

Live evidence: under a real model session started as a pipeline step, the guard refused an approval command and a write to the approval lock, and allowed `status`. Cycle 5 ran on "run cycle 5": the cycle start queued the first event, 17 finished tickets posted information-only summaries and 3 stalled ones held, the 5-hour limit paused the cycle and its armed resume fired at the reset, and the weekly limit stopped it.

## Revisit conditions

- The step lines cost too much in the conductor: then report ended steps only.
- Thomas installs the hourly heartbeat again: then the conductor need not poll after a usage pause.
- An approval is ever recorded that Thomas did not give: then add a second confirmation in the chat for cycle-level approval, or a signed approval only Thomas's own client can produce.

## Status history

- 2026-12-13: Draft created in exploration (revision 1: conductor workers).
- 2026-12-13: Revised: workers dropped, pipeline managed by the conductor (Thomas's decision).
- 2026-12-13: Revised during plan review, round 1: questions and approvals only through the conductor chat (Thomas's decision); pipeline step sessions are guarded; the guard's reach is stated; the 5-hour pause resumes by itself and the end of the cycle ends the mode.
- 2026-12-19: Finalised by verification — implementation confirmed the decision; live checks and the measured cost recorded under Implementation notes.
