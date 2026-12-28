# ADR-401: Checks can run before a merge into the integration branch, and stop failing for reasons outside the change

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** Thomas (both merges, 2026-12-23); as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Amends:** [ADR-121](121-lum-312-openapi-breaking-warn-gate.md) (where breaking API findings fail), [ADR-305](305-lum-1025-web-e2e-runner-watchdog-split.md) (what a memory stop does), [ADR-342](342-lum-1059-egress-proofs-every-push.md) (what the egress proofs wait for)

## Context
The full checks ran on pushes to the integration branch (`dev`) and on pull requests into the release branch, not on pull requests into `dev`. A broken test therefore showed up on `dev` first. Some runs also failed without any fault in Lumogis: the API check reported changes nobody had released yet, the memory watchdog stopped the browser tests, and an egress proof found its fixed address range held by another job's Docker network.

## Decision
- **Before a merge, on request.** The label `full-checks` on a pull request into `dev` runs the CI workflow, the browser journeys and the maintainer checks. Every push to the labelled pull request runs them again. Several pull requests share one run when they are merged together on one draft pull request.
- **Breaking API changes** are listed on `dev`, and on pull requests into it, without failing. A pull request into the release branch still turns red on them.
- **A memory stop** of the browser journeys gets one second try, on a new stack, once memory has calmed down or ten minutes have passed. Only the watchdog's own exit status leads to it; a failing test never does. The first try's evidence is kept. Runs of the full suite (nightly, manual, release) get no second try.
- **The egress proofs** start after the unit and integration tests of the same run, whether those passed or not. They also wait, for up to six minutes, while another CI job's network holds the fixed address range. This solves the clash within one run. A second run's service network can last longer than the wait, and networks from outside CI are not waited for.

## Alternatives considered
- **Full checks on every pull request into `dev`:** not chosen. They take 40 to 50 minutes on two shared runners.
- **A required check that blocks the merge:** not available on the current GitHub plan.
- **Trying again after any failure:** not chosen. It would hide tests that fail by chance.
- **Other addresses for the egress proofs:** not chosen. They test the production proxy configuration, which names fixed addresses.

## Consequences
**Easier:** a batch can be proven before it reaches `dev`, and a red `dev` more often means a real fault.
**Harder:** a checked merge takes 40 to 50 minutes longer, and the runners are busy in that time.
**Future work must know:**
- Nothing enforces the label, and nothing locks a merge into the release branch. Look at the API check there before releasing.
- Checks that depend on which files changed skip themselves in a labelled run when they are not affected. A push to `dev` always runs them.
- The label works only in the project's own CI; the published source doesn't carry that workflow.
- Workflows that start by path (Paperless integration, the text cleaner image) are not part of the labelled run and can still fail on `dev` first.
- Set the label when no run on `dev` is going. Some jobs use fixed names, ports or addresses.

## Revisit conditions
- The second try is needed often. In the first labelled run the watchdog stopped the journeys at a memory pressure of 10.02 (limit 10) with 5.6 GB still available, so the limit may be too strict.
- Required checks become available, or the runners get faster.
- The same address clash is reported on a user's machine (LUM-1138).

## Tracker linkage
- No ticket covered this work; backfill needed. Related: LUM-1138 (the address clash on users' machines), LUM-1025, LUM-1059, LUM-312.

## Testing retrospective
- Script tests cover the lock wrapper (including another job's network) and the shape of the browser workflow. The API check was run in strict and in report-only mode on a commit with findings.
- First labelled run: all 12 jobs passed in 49 minutes. It used the second try for real: the first was stopped, the second passed 139 tests.
- Not covered: a second try that fails on a real runner (tried with a stand-in only), and a real wait for another run's network.

## Status history
- 2026-12-23: Finalised by retrospective.
