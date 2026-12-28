# ADR-362: Live-stack proof of ingest ownership (LUM-884) runs as an opt-in lane on the seeded release-candidate stack

**Status:** Finalised
**Created:** 2026-11-11
**Last updated:** 2026-12-19
**Decided by:** claude-opus-5-5 (exploration (LUM-929))
**Finalised by:** verification 2026-12-19 (claude-opus-5-5)
**Relates:** [ADR 239](239-lum-855-kg-publication-as-built.md) (in-process graph mode cannot load in the standard Core image), [ADR 258](258-lum-962-approvals-do-mode-flip.md) (the approvals test this work exposed), [ADR 260](260-lum-961-kg-node-scope.md) (the graph scope bug this work exposed)

## Context

LUM-884 made `POST /ingest` an admin-only Rescan and moved ad-hoc ingest to the inbox watcher. The repo-root HTTP tests that prove ingest end to end (`tests/integration/test_graph.py`, `test_integration_flow.py`) and the knowledge-graph parity test (`test_graph_parity.py`) had not run green against that change. LUM-929 was a release gate for the public cut, so the cut waited on it.

The issue assumed that seeding `INBOX_OWNER_USER_ID` was enough. The code showed four further blockers:

- The suite's `api` fixture was unauthenticated, so every test skipped with a 401 on an `AUTH_ENABLED=true` stack.
- The tests dropped files in `ai-workspace/inbox`, while the release-candidate stack watches `WORKSPACE_HOST_DIR=./ai-workspace/workspace-test`.
- The parity test booted `GRAPH_MODE=inprocess`, which the standard Core image cannot load (ADR 239 section 4), and sent no token.
- The parity test ran `docker compose down -v` with no pinned project, so in the main checkout it would delete the household volumes.

## Decision

Prove LUM-884 live through a new **opt-in lane**, `make e2e-ingest-live`, built on `scripts/integration-public-rc.sh` and modelled on the restart end-to-end lane. It runs on the existing seeded `lumogis-test` stack with `AUTH_ENABLED=true` and `GRAPH_MODE=service`.

- **What the lane runs:** the two inbox-watcher files, selected by path (23 tests after the RSS tests are deselected).
- **Auth:** the repo-root `api` fixture logs in with the smoke credentials when they are set, and logs in again once on a 401.
- **Inbox path:** the tests take it from `WORKSPACE_HOST_DIR`.
- **Skips:** the lane fails when the junit `<skipped>` count is above zero, or the test count is below the pinned minimum.
- **Ownership is asserted:** the ingested row's `user_id` equals the signed-in admin's id, and Rescan refuses a body field (422) and a missing token (401).
- **Parity:** runs in its own pinned compose project (`lumogis-parity`) with auth off and loopback host ports, so it can no longer reach another project's volumes. It measures FalkorDB directly. The service-mode Rescan proof gates; the in-process comparison is marked `manual`.
- **Out of scope:** `public_rc` membership and product code. No product code changed.

## Alternatives Considered

- **Mark the two files `public_rc`:** rejected. It puts LLM- and network-dependent tests into the gate that `pytest.ini` defines as deterministic.
- **`make test-integration-full` on the release-candidate stack:** rejected. It runs the parity `down -v` against the stack under test, and selects far more than this issue covers.
- **Wait for a branch-built test environment (LUM-894):** rejected at the time. It had no bounded date and this issue was a release gate.
- **`pytest-error-for-skips` plugin:** rejected. A new dependency where a junit skip count does the job.

## Consequences

- The ownership fix is proven as production runs: auth on, a real seeded owner, an inbox file filed under that owner, and the knowledge graph in service mode.
- The default `verify-public-rc` selection stays deterministic, but its **result** changed. Once the `api` fixture signed in, a `public_rc` approvals test that had always skipped on auth-on stacks ran and failed. That was fixed separately (ADR 258).
- The live proof found a product bug: knowledge-graph Document nodes carried no `scope`, so visibility-filtered reads such as `/graph/stats` never saw them (ADR 260).
- The `api` fixture authenticates whenever smoke credentials are present. Other repo-root tests that skipped silently on auth-on stacks can start running; that is intended visibility.
- The parity test can no longer reach another project's volumes. Future harness code that calls `down -v` must pin a project name.
- The release-candidate preflight no longer stops the daily Qdrant; it checks Core and the release-candidate Qdrant port only.

## Implementation deviations

- **Parity fallback taken.** The read-only `services/lumogis-graph` mount works: in-process mode loaded the plugin and projected the Document. But llama3.2:3b returned unparsable extraction JSON, so the two phases cannot be compared deterministically. The in-process test is marked `manual`; the service-only Rescan proof gates. Whether in-process parity is retired or made deterministic is recorded against the graph release work.
- **The `verify-public-rc` consequence was first written wrong.** The draft said it "stays deterministic and unchanged"; that holds for its selection, not its result (see Consequences).
- **Two lane tests needed fixes after the first live run:** a stale `"extraction started"` assertion (the route returns `"extraction queued"`), and the `query_graph` calls, which the member Bearer overwrote the webhook secret on (LUM-1087). A hex per-run suffix was also replaced by a pronounceable one, because the small model dropped it from the entity name. After these, the lane ran 23 passed, 0 skipped on a stack built from the branch.

## Revisit conditions

- A branch-built test environment (LUM-894) ships: move this lane there and retire the host-venv path in `integration-public-rc.sh`.
- The standard Core image gains `services/lumogis-graph`, or `inprocess` is removed as a `GRAPH_MODE` token: drop the parity source mount, or retire the in-process half of the parity contract.
- The repo-root `tests/integration/` directory is renamed (LUM-756): update the lane's path selector.
- If the LLM-dependent tests cannot pass within their timeouts on the reference host, revisit whether "zero skips" covers them.

## Status history

- 2026-11-11: Draft created by exploration
- 2026-11-11: Revised by verification: the parity fallback, a `verify-public-rc` result change and a knowledge-graph scope bug (LUM-961) were recorded; finalisation deferred
- 2026-12-19: Finalised by verification. LUM-961 and LUM-962 are fixed (ADR 260, ADR 258), the live lane ran 23 passed, 0 skipped (LUM-1087), and the release-candidate `full-cycle` ran 17 passed, 0 skipped (LUM-962)
