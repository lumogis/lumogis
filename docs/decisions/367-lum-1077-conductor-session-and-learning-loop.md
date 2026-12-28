# ADR-367: Conductor session and learning loop for the agent workflow

**Status:** Finalised
**Created:** 2026-12-09
**Last updated:** 2026-12-21
**Decided by:** exploration (claude-opus-5-5), on the maintainer's answers of 2026-12-09; revised in implementation, after the one-day trial (2026-12-11) and after the push re-test (2026-12-21)
**Finalised by:** verification 2026-12-21 (claude-opus-5-5)
**Linear:** LUM-1077 (exploration LUM-963)

## Context

The agent workflow's autopilot runs in scripts and timers that report through channels the maintainer does not watch. Issue tracker comments do not notify him, the phone push service has no token, and the full record is only in the system journal. Twice it started work he did not know about, so it was paused, and each ticket now needs his approval. Two hourly supervisor tasks were tried and switched off. Runs produce plenty of evidence (run records, failure notes, corrections), but nothing reads it back, so the same failures recur, most often timeouts of the implement and verify steps. The maintainer asked for an agent that keeps him informed in the chat he already uses and starts fresh sessions when context or credits call for it. He also asked for a loop that learns from runs: it may apply low-risk changes itself and must report them.

## Decision

Run one long-lived **conductor** session on the development VM, reachable through Remote Control.

- **Feed.** One event feed script wakes it whenever a pipeline, merge, approval, escalation or usage threshold changes state.
- **Reports.** It reports every change as one chat line. Session titles are off by default, because the session service holds each title change for an approval card; the maintainer can turn them on for milestones.
- **Approvals.** It relays approval summaries and records approvals.
- **Handoffs.** It hands itself off to a fresh session through a written state file. The rule is relative to the session's **floor**, what a bare session costs at start (about 72k tokens in the 2026-12-09 proof of concept), not a fixed figure. A conductor at a boundary hands off at floor + 100k, a worker at a boundary with a new task ahead at floor + 150k, and any session whose cache has expired (60 minutes idle) at floor + 50k. Every session hands off at the 400k hard ceiling. A fixed 150k would leave only about 78k of working context.
- **Workers.** The conductor's odd jobs (a diagnosis, a probe, a fix pass) run as background subagents. A background subagent cannot see its own context size, so the guard hook that already checks its tool calls reads its transcript. Once at about 170k and once at about 250k tokens, it adds a reminder to write a handoff note now. A worker session of its own starts only when the maintainer asks for one (ADR-368).
- **Usage override.** The maintainer can let one ticket start once over the usage limit. The override is bound to that ticket and expires after 12 hours. It never covers extra-usage overage, the start consumes it, and workers cannot write it.

All gating stays in the existing tested scripts: the usage gate, the approval gate, one pipeline at a time, and deterministic merges.

A **learning loop** builds on that:

- **Capture.** Every run appends a structured ledger line: per-step cost, session, attempts, stop class, usage delta and interventions. A run that ends on a signal records `crashed` with its process id and host. A run that never wrote a line is backfilled from its run record.
- **Distil.** When the maintainer calls the run review (there is no schedule), code aggregates everything since the last review. One small model pass then writes a ranked report with proposals.
- **Apply.** Changes on a code-enforced allowlist are applied and reported: raise-only step timeouts within fixed bounds, and limit-wait hours. A "hung or slow?" timeout raise is applied only with the maintainer's recorded approval, under the same bounds. Everything else is proposed. The loop never edits gates, tests, verify criteria, thresholds, models or budgets.
- **Measure.** Each change is measured against its baseline, and a change that did not help is reverted.
- **Read back.** Short curated lessons per pipeline skill are appended to the next run's step prompt: at most 40 checked lines, plain bullets only, with the exact text agreed by the maintainer. A file that fails the check is not injected.

**Proof-of-concept facts (2026-12-09).**

- Setting a session title works but raises a permission prompt.
- Archiving a session also removes the child's worktree.
- A session reading its own context size mid-turn gets 0, so it reads its size from its last finished turn.
- A journal filter on a unit-name glob misses units created after it starts. The feed watches the user journal for the unit prefixes, and also watches the run records, because not every run is a unit.

**Push delivery.** No phone push has ever reached the maintainer's iPhone. The proof-of-concept push did not arrive, and the re-test with the phone locked and the app closed (2026-12-21) failed too. The maintainer chose chat lines only. Needs-you events are chat lines, and no other push service is used. The feed already marks which lines need him, so a working push later changes only the sender.

This revises the portfolio agent decision that event steps have no model session: the conductor is an attended session, not an event step.

## Alternatives Considered

- **The harness's coordinator-with-threads feature:** its concurrency limits are advisory, and threads resume on their own after a limit reset. That conflicts with one job at a time and per-ticket approval. Support on the VM bridge is unverified.
- **Reviving the hourly supervisor tasks:** updates come up to an hour late, each one is a full cold start, and the tasks acted without telling the maintainer.
- **Status without a model (a status document, a phone push service):** the cheapest option, kept as the fallback. It neither reports in the chat nor manages sessions.
- **Lessons only, without metrics:** cannot tell a real lesson from an invented one.
- **Skill eval suites first:** right for skill-text changes later, but premature before a failure set exists.
- **A token-based phone push service for needs-you events:** offered when the push re-test failed. The maintainer chose chat lines only.

## Consequences

**Easier:**
- The maintainer sees state where he already is, without asking.
- Approvals happen in chat.
- Long conversations are handed off before they get expensive.
- Recurring failures get a ranked answer whenever the maintainer asks.
- Safe tuning happens without a session.

**Harder:**
- One more long-lived component to keep small. Its wakes cost tokens, so the feed must stay filtered.
- It depends on session-management tools that are not publicly documented.
- Timeout values are owned by the loop's policy file, so hand edits go there or into a one-run environment override.
- Needs-you events reach the maintainer only when he reads the chat.

**Future chunks must know:**
- Run records gain cost, session, attempt and stop-class fields, a process id and host, and a `crashed` status written by signal handlers. Readers must accept older records without them.
- Version 1 of the run ledger is the learning loop's contract. A breaking change bumps its version.
- The portfolio events-off switch must be one variable, read the same way everywhere.

## Implementation notes (verification, 2026-12-21)

The implementation matches the decision, with three changes made after it was drafted:

- **The conductor starts approved work.** The draft said the conductor never starts a pipeline itself. ADR-361 changed that: on the maintainer's word in the conductor chat, it starts approved tickets on the existing pipeline, and it no longer runs pipeline steps as workers.
- **Workers became background subagents.** The session service holds every session start, message, archive and title change for an approval card. So routine work avoids those calls (ADR-368), and archives are batched at the end of a ticket.
- **Push delivery is chat lines only** (see Push delivery above).

The 2026-12-11 one-day trial found nine faults, all fixed on 2026-12-12. These were: the feed replayed history after a restart; merged runs were reported as "merge due"; a stuck approval did not say NEEDS YOU; there was no usage override; workers did not get the headless flag, did not report their worktree, and could not continue in another worker's worktree; the done check refused staged work; cost was read from the wrong place; two templates began with a slash command; and subagents were not reminded to hand off. In the trial, the conductor relayed an approval, ran a chain of four workers, and handed itself off at 185k tokens.

Live evidence:
- A pipeline run killed by SIGTERM on 2026-12-14 recorded `crashed` with its process id and host.
- The first run review on full history wrote a ranked report on 2026-12-09.
- The review of 2026-12-20 applied three timeout raises with the maintainer's approval: thinking steps 25 to 37 minutes, implement 90 to 135, verify 50 to 75. Each has a commit and a change record.
- Lessons for the implement and verify steps were agreed on 2026-12-20. The next pipeline runs logged that the verify lessons were appended to the prompt.
- Over 9 days (2026-12-11 to 12-19, through cycle 5) the conductor woke 404 times and cost USD 59.49. Most wakes were pipeline events. Quiet wakes peaked at 11 a day, against a ceiling of 12. The review has no evidence yet on what drove the busy days, so it proposed no change.

## Revisit conditions

- If the platform's session tools change or disappear, fall back to the no-model status path and re-evaluate the coordinator feature.
- If the coordinator-with-threads feature gains enforced concurrency and runs on the VM bridge, re-evaluate replacing the custom conductor.
- If the conductor costs more than about 5% of the weekly plan in a normal week, cut its wakes or move status to the no-model path.
- If two auto-applied changes in a row are reverted for not helping, suspend auto-apply and review the policy.
- If reviews are not called for weeks while runs keep failing the same way, reconsider a schedule.
- If phone pushes from the bridge start to arrive, send needs-you events as pushes again.
- When the maintainer moves from per-ticket approval to a standing budget, revisit what the conductor may start on its own (ADR-361 records the current scope).

## Status history

- 2026-12-09: Draft created in exploration.
- 2026-12-09: Revised after the maintainer's answers: session handoffs without asking, no weekly schedule (a review on demand), and the events-off switch fixed separately.
- 2026-12-09: Revised in implementation: the handoff rule is floor-relative; proof-of-concept facts and the push fallback added; workers are background subagents.
- 2026-12-12: Revised after the one-day trial: the handoff reminder for subagents and the one-time usage override.
- 2026-12-21: Finalised by verification. Implementation confirmed the decision. Revised: push delivery is chat lines only after the failed re-test; the conductor starting approved work is recorded in ADR-361. Live checks and measured cost are under Implementation notes.
