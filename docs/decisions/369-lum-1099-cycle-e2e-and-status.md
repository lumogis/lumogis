# ADR-369: Web E2E on the cycle branch mid-cycle, and a cycle status that stays true after any merge

**Status:** Finalised
**Created:** 2026-12-21
**Last updated:** 2026-12-21
**Decided by:** exploration (claude-opus-5-5); revised in plan review (self-review and two critique rounds)
**Finalised by:** verification 2026-12-21 (claude-opus-5-5)
**Linear:** LUM-1099

## Context

In a portfolio cycle, verified runs merge into a local cycle branch that is never pushed, so CI never sees it. The merge gate runs the Python, graph and web unit checks, but no browser tests. In cycle 5 about 16 browser specs went red only after the cycle reached `dev`, almost all from tickets colliding with each other, and the suite took two days to get green. The per-cycle status document was also left stale: it is rendered only from the ticket-starting step, which runs on run-exit and approval events for the current cycle, and it had no notion of the cycle having been merged into `dev`. A hand merge therefore left it showing stalled tickets and open questions that no longer existed.

The constraints: one development VM shared by the dev stack, the self-hosted CI runner and the pipelines; untrusted, agent-written code on the cycle branch; no model session may hold the Linear key; agents never push cycle branches.

## Decision

Run the same fresh-stack Web E2E lane that CI runs for every `dev` push, locally on the cycle tip: its stack steps move out of the workflow into one shared script that CI and a new code-only cycle runner both call. The runner starts only once the script is on `dev`, so CI has proven it first. Before any cycle code runs, it compares the cycle's rendered stack with `dev`'s and refuses (and asks) when the cycle makes the test stack reach the host further: a privileged container, a host namespace, a new capability, a device, a mount outside the checkout, a published port that is not a Docker-assigned loopback port. The maintainer can allow such a change for one cycle, by its number in the refusal, in a local list that the tested code cannot write; the refusal never asks the maintainer to run text taken from the cycle. Other changes to compose files, Dockerfiles or the Makefile are tested as `dev` will run them. It runs sandboxed with no Linear key and holds the one-at-a-time slot. Mid-cycle, after every few ticket merges, it runs the journey set plus a capped number of other spec files: half of the slots for specs touched since the last run, half for specs touched earlier in the cycle, each side counting specs that changed and specs that import a changed test helper or app module, least recently run first, so every changed spec runs within a few checks. A mid-cycle run is never the full suite. It defers while the machine is busy or short of disk, never frees disk itself, and says so once if it has been deferred for half a day. It runs the full suite once before the cycle is called ready for review. A stopped or killed run removes its test stack, and a run removes any leftover stack of the same cycle before it starts. A red run raises one escalation naming the failing specs and the tickets that touched them or merged since the last green run. The status document is refreshed by a code-only timer that renders locally and calls Linear only when the content changed, and it now reads git: the cycle and `dev` heads, whether the cycle is merged into `dev` (and pushed; judged from the cycle's recorded merges, so a cycle that has merged nothing never reads as merged and a deleted cycle branch still does), the stack's built commit and the last E2E result. Escalations that git already answers (the ticket or the whole cycle is in `dev`) resolve there too. Before saying where a cycle stands, the conductor prints the same git facts with a key-free, network-free command.

## Alternatives Considered

- Running the tests against the long-lived dev stack: it is already claimed, so the first-run and invite journeys cannot run as in CI, and it would fill the stack Thomas reviews with test data.
- Pushing the cycle tip to a scratch branch and dispatching the CI workflow: least new code, but it changes the rule that cycle code is never pushed and needs a GitHub token in an unattended job.
- Running the workflow locally with `act`: jobs run in containers rather than on the runner host the workflow assumes.
- Waiting for the planned "app built from a branch" test tier: the right long-term home, but much larger; it should wrap the shared script later.
- The journey set alone (would have missed seven of cycle 5's eight failing spec files) or the full suite at every check (about nine hours of machine time per cycle).
- Widening a mid-cycle run to the full suite whenever a test helper or the test configuration changed: in the previous cycle a helper changed at the 4th of 21 merges, so every later run would have been the full suite, the same nine to ten hours.
- Refreshing the status from a git hook (a key-reading process would start inside model sessions), from the merge step itself (misses hand merges), from a file-watch unit (fragile on git's reflogs; possible later refinement), or by re-enabling the hourly ticket heartbeat (costs credits and was switched off on purpose).

## Consequences

- Agent-written code from the cycle can still reach the host's container daemon, from the sandbox and from the test stack's control service. The check above stops accidental changes, not hostile code; closing that path is separate work.
- A ticket's own browser breakage, and collisions with specs or helpers that earlier tickets of the cycle changed, show up within a few merges, while the tickets are still fresh. Collisions that pass only through the user interface (an app change that breaks a spec which does not import it) are found at the full run before review. Both are before the cycle reaches `dev`, where cycle 5 found them.
- A mid-cycle run holds the machine for roughly 35 minutes, during which no pipeline starts; on the previous cycle's numbers about five hours per cycle in all, including the full run. The cadence and the cap are settings.
- Specs left out by the cap in one mid-cycle run come first in the next; changes only the full suite would show are found at the full run before review, not earlier.
- A run needs free disk on the machine (one image set per cycle, the web dependencies and a checkout). The runner records what each run costs and never prunes; freeing disk stays the maintainer's job.
- Git rules close open questions unattended and never reopen them, so each rule that closes one needs positive evidence, not ancestry alone.
- The CI workflow's stack steps live in a script, so CI and the cycle runner cannot drift; the script ships in the public tree and uses no internal workflow names.
- The status document is at most about ten minutes behind any merge, whoever made it, and says when the cycle is merged into `dev`. Nothing else in the pipeline needs the Linear key for this.
- The conductor's cycle reports rest on git, not on the document or memory.
- Future work on the "app built from a branch" tier must build on the shared script and extend its lock to the cycle runner.

## Revisit conditions

- If a mid-cycle run beside the dev stack regularly takes over 40 minutes or trips the memory watchdog: lower the cadence or move runs to idle windows only.
- If the no-push rule for cycle branches is lifted: reconsider dispatching the CI workflow on a scratch branch instead of a local stack.
- If the "app built from a branch" test tier ships: run the cycle E2E through it.
- If ten minutes of status lag proves too slow in a cycle review: add a file-watch trigger on top of the timer.
- If runs are deferred for disk in more than one cycle, or a run costs more disk than it gives back: raise the floor or have the runner remove its own image set after each run.
- If the full suite is sharded or sped up below about 20 minutes: run it at every check instead of the selection.

## Status history
- 2026-12-21: Finalised by verification: the implementation matches the decision. Three corrections made in verification: the busy check skips the unit whose event starts a run (it is ending; counting it would have held every run off while tickets merge back to back), a mount that leaves the checkout through a symlink is named by its target (so the same change reads the same in every run and can be allowed), and allowing a stack change stays with the maintainer even through a wrapper command. A stopped run is recorded as stopped only when the stop came from outside (a signal, a kill, a timeout or the memory limit), not when the runner exited non-zero itself.
- 2026-12-21: Draft created in exploration
- 2026-12-21: Revised during plan review, round 2: a cycle counts as merged into `dev` only when its recorded merges are all in `dev`, so a fresh cycle branch equal to `dev` (the live state at review) is not read as merged and a deleted branch still is; mid-cycle slots are split between recent and earlier changes and rotate; app modules imported by specs count as helpers; a refused stack change is allowed by number and for one cycle only, never by pasting text from the cycle; disk is a stated gate with a once-only deferral notice.
- 2026-12-21: Revised during plan review, round 1: mid-cycle runs are never widened to the full suite; they take a capped set of changed specs and specs that use changed helpers (the previous rule would have made almost every mid-cycle run of the previous cycle a full run). A refused stack change can be allowed by the maintainer. Leftover test stacks are removed on a stop and before each run.
- 2026-12-21: Revised during plan review (self-review): the runner refuses on how far the rendered stack reaches the host, not on any change to the stack's build files. In the previous cycle the file rule would have refused from the 8th of 21 merges on, including the full run before review, and it did not stop hostile code, which reaches the container daemon either way.
