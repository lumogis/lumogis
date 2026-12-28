# ADR-393: Member mail servers follow the outbound policy, MCP reads are clamped, an undo is claimed first

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-914
**Amends:** none

## Context
The second security audit left several low findings in Core. This record covers the first four that were fixed: a member's own SMTP host skipped the outbound address check, MCP read tools took any limit, two simultaneous undo requests could both run, and a route documented as loopback-only did not check.

## Decision
- A member's own SMTP host passes the outbound address policy before the connect test and on every send, since stored hosts can predate the check.
- MCP read tools clamp `limit` to 1–100 and `max_tokens` to 100–16,000. Clamped, not refused.
- An undo claims its audit row with a conditional update before it runs, and gives the claim back if the undo fails.
- `POST /bundled/start-library-index` refuses callers from other machines.

## Alternatives considered
- **Relying on the bounds in the MCP manifest:** not chosen; the SDK does not enforce them.
- **Checking the SMTP host only when it is saved:** not chosen; older rows and the generic credentials route would bypass it.

## Consequences
**Easier:** an undo runs at most once at a time.
**Harder:** if Core crashes in the middle of an undo, the action stays marked as reversed. `reversed_at` means claimed or done.
**Remaining risk:** the mail connection resolves the name again after the check, so a changing DNS answer can still get past it.

## Revisit conditions
- The same gap is closed for feeds, pages and IMAP: close it here too.
- An MCP client needs more than the bounds allow.

## Tracker linkage
- LUM-914 stays open for the remaining findings.

## Testing retrospective
- `test_action_reversal_claim.py` and cases in the MCP, SMTP, index and audit tests. The undo race was also tried on real Postgres with a one-off script.

## Status history
- 2026-12-23: Finalised by retrospective, after the code was merged. There was no written plan.

## Amendments

* **2026-12-23:** The remaining findings were closed by [ADR 388](388-lum-914-core-api-hardening.md).
