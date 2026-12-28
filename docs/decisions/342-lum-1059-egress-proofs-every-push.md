# ADR-342: The live egress proofs run on every push, one at a time per host

**Status:** Finalised
**Created:** 2026-12-14
**Last updated:** 2026-12-14
**Decided by:** exploration (claude-opus-5-5); extended in planning and plan review (round 1)
**Finalised by:** verification 2026-12-14 (claude-opus-5-5)

**Builds on:** [ADR 178](178-lum-625-email-imap-egress-containment.md) (the two IMAP egress layers these proofs check), [ADR 304](304-lum-758-imap-egress-allow-reload.md) (the allow-file watcher the Layer-2 proof covers), [ADR 257](257-lum-720-ci-live-backends-self-hosted.md) (CI on self-hosted runners that share one Docker daemon)

**Linear:** LUM-1059

## Context

Three live Docker tests prove egress containment against a real container network: the Layer-1 scoped guard, the Layer-2 email IMAP proxy with its allow-file watcher, and capability containment. Two of them ran in CI only on pull requests, and changes reach the integration branch without pull requests, so they had not run since they were written. The proofs mount the production Squid configuration, which matches traffic sources by fixed addresses in one subnet (`172.31.0.0/24`). Every CI runner shares one Docker daemon, and each proof uses a fixed compose project name. So two proofs that run at the same time, from the same run or from pushes to two branches a minute apart, break each other. A proof that is killed part-way leaves a network behind that blocks the next one.

## Decision

The egress proof job runs on every push and pull request, like the rest of CI. Each live egress proof runs through one wrapper, `.github/scripts/with-egress-lock.sh`, which takes a host-wide file lock (`flock`) held by the runner user, with a timeout below the job timeout (600 s by default; exit 75 when it is not acquired). While it holds the lock, the wrapper first removes any leftover stack of the three egress test projects, by exact project name and through each project's own compose file, never by prefix, label or prune. The proofs keep the production Squid configuration and its fixed subnet. The image build and dependency installs stay outside the lock.

Two further rules come with running on every push:

- **The guard proof tests its own build.** The job tags the orchestrator image it builds per run (`dev-lumogis-ci-egress-guard-<run>-<attempt>`), hands that tag to the proof, and removes it in a final step that also runs under the lock. A push to one branch can then never test another branch's image, and CI never overwrites the `dev-lumogis` image a checkout's own stack recreates from.
- **A foreign holder of the subnet is named, not removed.** Under the lock, the wrapper prints one warning for every Docker network outside the three egress projects that holds an address in `172.31.0.0/16`, so a "Pool overlaps" failure says which network caused it. It never removes a network it does not own.

The capability containment test now fails, rather than skips, when Docker is missing and `LUMOGIS_REQUIRE_DOCKER=1` is set, as its two sibling tests already did, so a broken runner cannot report the lane green.

## Alternatives Considered

- **A nightly schedule:** reports a day late against a batch of commits, and saves nothing because the proofs take about two minutes.
- **Running only when certain paths change:** the Layer-1 proof exists to catch breaks from configuration that no path list would name.
- **A shared concurrency group with the new `queue: max` setting:** the pinned actionlint rejects the key, job-level support is unconfirmed, and it clears no leftovers.
- **A shared concurrency group with the default single waiting slot:** cancels a waiting proof when a third arrives, which leaves a silent gap.
- **Chaining the two jobs:** serialises only within one run.
- **A separate test subnet:** would need a rewritten copy of the Squid configuration, so the shipped file would no longer be tested.
- **Merging the proofs into one job:** renames checks and still collides across branches.
- **Reusing the stale CI stack sweeper:** it removes stacks by age and only when the name and an ownership label match its contract; widening that contract would weaken the one script that removes stacks by age.
- **A lock in the Makefile targets for hand runs:** `flock` is not available on every contributor's machine, and the targets are public.

## Consequences

- Every change that reaches the integration branch is checked against the Layer-1 allowlist, the Layer-2 source scoping and the allow-file watcher.
- Proofs from different runs wait for each other instead of failing or cancelling. One runner can be held for a few minutes while it waits.
- A proof killed mid-run no longer blocks later runs: the next locked run removes its stack.
- Every push now pays the guard job's image build, and a dependency change pays a cold build, which can overrun the job timeout as it already could on pull requests. Path-gated runs on pushes are the fallback (see Revisit conditions).
- Hand runs on the CI host do not take the lock, and a CI sweep can remove a hand-run stack of the same project. Operators still wait for CI's egress stacks to finish before running these proofs by hand.
- A hand-run release-candidate stack with the egress overlay holds `172.31.0.0/24` without the lock, and any network the daemon's default address pool places in `172.31.0.0/16` does the same; proofs then fail at `compose up`, with the holder named in the log. The durable fix is a daemon address-pool setting that leaves `172.31.0.0/16` out, which is host configuration.
- A future general host lock for shared test stacks should take over this lock (its path under the runner user's `~/.cache/lumogis-ci/`, `flock -w`, exit 75, sweep only under the lock) instead of adding a second convention. A new live egress proof with a fixed project joins the wrapper's project table; its contract test fails when a compose fixture pins `172.31.` without being listed.

## Revisit conditions

- actionlint accepts `concurrency.queue`, and GitHub confirms `queue: max` at job level. At that point a native group can replace the file lock, but the exact-name sweep stays.
- CI moves off a shared daemon, for example to one VM per job or the test-runner image with its own daemon. The lock is then unnecessary.
- The Squid configuration stops matching sources by literal address. Separate test subnets then become possible.
- CPU contention on the runner host becomes a problem. The proofs then move to path-gated runs on pushes, and keep running on pull requests into the release line.

## Status history

- 2026-12-14: Draft created in exploration
- 2026-12-14: Extended in planning and plan review, round 1 — a per-run image tag for the guard proof, the untag step under the lock, a warning for foreign networks on `172.31.x`, and the containment test's Docker escalation. The decision itself (lock plus exact-name sweep, build outside the lock) did not change.
- 2026-12-14: Finalised by verification — implementation confirmed the decision. The first green run of these jobs on a push to the integration branch is still pending at finalisation.
