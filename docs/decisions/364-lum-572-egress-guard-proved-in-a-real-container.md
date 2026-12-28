# ADR-364: The egress guard is proved against a real container environment, not a supplied one

**Status:** Finalised
**Created:** 2026-07-31
**Last updated:** 2026-12-19
**Decided by:** exploration (LUM-572)
**Finalised by:** verification 2026-12-19 (claude-sonnet-5-5)

## Context

`build_allowlist` composes the Layer-1 allowlist from the process environment (`POSTGRES_HOST`, `QDRANT_URL`, `FALKORDB_URL`, `NTFY_URL`, `OLLAMA_URL`) and from database state (the instance privacy mode). Every earlier test supplied both itself, so the guard's logic was covered and its inputs were not. A compose overlay that renamed a service or dropped a variable would silently yield an allowlist too narrow (blocking local traffic) or too wide (permitting egress the guard exists to stop). Neither is a logic bug, so no unit test can see it.

## Decision

A compose lane asserts the allowlist a real container actually computes. An in-container probe enters a real `tethered.scope()` with the allowlist built from the real merged environment and attempts TCP connects. It runs against real Postgres and Qdrant plus one stub container that is reachable on the network but absent from the allowlist.

Every claim carries a negative control, because each has a degenerate form that passes for the wrong reason:

- Local backend traffic connects inside the scope (otherwise "blocked" would pass by blocking everything).
- The off-allowlist stub is blocked inside the scope, and is reachable outside it (so the block is the guard, not the network).
- The allowlist is read out of the running container, must contain the real backend hosts and must not contain the stub.
- The raised error is tethered's own blocked-egress type, not a bare refused connection (which a disabled guard also produces).

Rejected: a route-level 503 test with two stub models. `build_allowlist` adds every configured model's own endpoint to the allowlist, and `is_local_model` is a substring test with `LOCAL_ONLY` as the default, so the stub would be refused by privacy policy before the guard ran. The guard blocks secondary egress during a call, never the model's own endpoint. Route wiring stays owned by the existing unit tests.

The lane also (a) wires the email IMAP egress lane into CI and (b) covers the proxy allow-file watcher (applies a new host with no operator action; ignores a byte-identical rewrite), each negative bracketed by a canary change so "did not reload" is distinguishable from "watcher was dead". `LUMOGIS_REQUIRE_DOCKER=1` in CI turns a missing Docker into a hard failure, because the integration skip escalation is scoped to a different directory. The vacuity check was run: replacing the scope with a null context fails exactly the assertions that depend on the mechanism.

## Consequences

- A compose change that breaks the allowlist now fails a test. Test infrastructure only; no production code changed.
- The lane is Docker-dependent and slow (about 35 seconds); the skip is a failure in CI.
- Deviations since the first implementation: the IMAP lane was wired into CI only after its assertions were rebuilt on certificate identity (LUM-763); the jobs were first pull-request-gated and now run on every push and pull request, serialised by a lock script (LUM-1059); the overlay lives under `tests/compose/` (LUM-1069); the BuildKit cache was dropped on the self-hosted runner. The `LUMOGIS_EGRESS_ALLOW_WATCH=0` watcher case was not built (it needs a second stack lifecycle); it is recorded as a note beside the watcher tests.

## Revisit conditions

- If a compose-env regression reaches production despite this lane, revisit what the allowlist is asserted against, not how often it runs.
- If a further connector grows an egress lane, factor the compose harness; the third copy is where such fixtures drift.
- `EGRESS_GUARD_CEILING` (process-wide, a different flag) has no compose coverage here; LUM-636 tracks its live reload.

## Status history

- 2026-07-31: Draft created from exploration. Scope decided with the maintainer.
- 2026-12-19: Finalised by verification. Implementation confirmed the decision; deviations listed under Consequences.
