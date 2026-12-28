# ADR-399: The page asks the server for a mailbox's clean-up

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-1142
**Amends:** ADR-183 (how a clean-up is found again, closed and undone)

## Context
A clean-up runs for hours, one step per mail check. Only the open page knew its id. After a reload its list and undo were gone, and the job, waiting for a choice nobody could make, blocked every new one.

## Decision
- One address returns the mailbox's open clean-up, else its newest one. The page keeps no id of its own, so every tab and device shows the same job.
- A waiting job can always be closed: filing nothing ends it, and so does an undo with nothing to take back. While a mail check may be writing, the next check closes it.
- A person's undo wins. The worker moves a job on only from the state it loaded, and a choice counts only while the job still waits for one.
- An undo gives up after 20 checks that took nothing back. Each such check moves on to the next 200 changes, so 200 that can never be put back don't hide the ones behind them. Checks that did take something back don't count. It ends sooner when a check finds that the rest can never be put back, and the page says how many.
- Only the newest finished clean-up can be undone on the page, and not while another is open.

## Alternatives considered
- **Remembering the id in the browser:** not chosen; another device or a cleared browser loses it again.
- **An address that returns only the id:** not chosen; two requests, and tabs could disagree.
- **A list of all clean-ups:** not chosen; more than the problem needs.
- **Closing a waiting job after some days:** not chosen; the person can close it, and a list that disappears is the fault being fixed.

## Consequences
**Easier:** leaving the page is safe.
**Harder:** nothing known.
**Future work must know:** the worker's forward steps, the approval and closing at once name the state they start from. An undo doesn't: it wins from any state.

## Revisit conditions
- Labels wait for approval too (LUM-1144), or a clean-up runs without waiting for mail checks.

## Tracker linkage
- LUM-1142. Features: LUM-646.

## Testing retrospective
- Service, route, web and real Postgres tests. The Postgres ones cover the order of jobs, the user filter and the unique index.
- Not tried against a real mail server. The two browser tests with a mocked server need a running Lumogis.
