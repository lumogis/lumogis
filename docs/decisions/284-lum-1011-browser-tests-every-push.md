# ADR-284: Browser tests on every push to `dev`, on an isolated self-hosted stack that claims itself
**Status:** Finalised
**Created:** 2026-11-23
**Last updated:** 2026-12-03
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1011); revised at /review-plan --arbitrate R1; finalised by /verify-plan --headless
**Linear:** [LUM-1011](https://linear.app/lumogis/issue/LUM-1011/browser-tests-run-on-every-push-to-dev-on-a-fresh-stack-with-an-admin)
**Plan:** `.cursor/plans/LUM-1011-browser-tests-every-push.plan.md`
**Exploration:** `.cursor/explorations/LUM-1011-browser_tests_every_push.md`
**Draft mirror:** `.cursor/adrs/LUM-1011-browser_tests_every_push.md`
**Amends:** [ADR 064](064-lum-60-web-e2e-ci.md) (triggers, label gate, runner and secret handling)

## Context

The Playwright suite (`clients/lumogis-web/tests/e2e/`) ran only on a labelled PR into `main` or by hand (ADR 064). Even then, 39 of 177 tests skipped: admin specs (LUM-864), the fresh-install claim, and the two-member proofs. Day-to-day `dev` work was never checked in a browser. The rest of CI runs on two self-hosted runners that share one Docker daemon with a long-lived stack, on an 8 GB machine. ADR 257 settled that CI must not hold fixed host ports there. The lane must be isolated, must provide an admin and a second member, must prove the first-run claim, and must not let a skip pass as a pass.

## Decision

`web-e2e.yml` runs on `push` to `dev`, on PRs into `main`, and by hand, on `[self-hosted, lumogis-laptop]`, with no label gate. A push to `dev` always runs; PRs keep the path gate. Each run gets its own compose project (`lumogis-ci-web-e2e-<run>-<attempt>`, a prefix reserved for CI) with Docker-assigned loopback ports, read back with `docker compose port`. The overlay is `docker-compose.web-e2e-fresh.yml`, merged after `docker-compose.web-e2e-ci.yml`. Lane containers have memory caps (swap cap equal to the memory cap) and `oom_score_adj: 500`, so they lose before another stack does. A start-of-job check refuses to run on a host with under 1.5 GB available. `LUMOGIS_PUBLIC_ORIGIN` is empty, so CSRF follows `Host`. There is no global prune. Teardown removes only this project, and a sweep removes only CI-labelled projects of this lane that are over 120 min old.

The stack starts **unclaimed**. A Playwright setup project (`setup-claim`) runs `setup_first_admin` first: layout checks at both viewports, the claim at 390 px, "setup closed" at both. A second setup project (`setup-household`) seeds a second member through `POST /api/v1/admin/users` (201 or 409). Both run only as dependencies under `LUMOGIS_E2E_FRESH_STACK=1`; without it a claimed stack still works. Credentials are generated per run, so no repository secrets are needed. The whole suite then runs once (`--workers=1`, no split) with `LUMOGIS_E2E_EXPECT_ADMIN=1`.

A JSON-reporter script (`clients/lumogis-web/scripts/playwright-skip-summary.mjs`) lists every skipped spec and its reason in the job summary. It fails the job on any skip that is not on a short allowlist keyed by **both** spec file and reason. Each entry has a reason, and anything beyond the starting entries also needs an issue. Search, invite → redeem → first sign-in, and member isolation get new specs at desktop and 390 px.

## Alternatives Considered

See `.cursor/explorations/LUM-1011-browser_tests_every_push.md`.
- Fixed off-default ports + a concurrency group: rejected in ADR 257, because a leftover container breaks the next run.
- Stay on `ubuntu-latest`: billed minutes and a cold build on every push. This is the **fallback** if the measured runs show the runner host cannot carry a second stack.
- Docker-in-Docker: privileged, with a cold cache (ADR 064).
- A fast/slow split now: half the suite would stop running on `dev`. Deferred until the job exceeds 30 min.
- A separate fresh-install job (two stacks, claim at both viewports): ~8–10 min more per push for 6 tests.
- Creating the member through the invite UI chain: one invite bug would cascade into every two-member spec.
- A third-party summary reporter: a new dependency, and it cannot fail on an unexpected skip.

## Consequences

- Every push to `dev` proves first run, sign-in, chat (send, stop, model pick), documents (route-mocked upload and ask), search, invite, member isolation and settings in a browser at two sizes. The admin and two-member specs run (LUM-864 closes once a run on the real runner shows it).
- The slim stack has no embedder, so a real upload never becomes a document. Document-sharing specs skip under `LUMOGIS_E2E_NO_EMBEDDER`, and member isolation seeds document rows by SQL. Giving the lane an embedder is later work.
- One runner is busy about 25–30 min per push (measured: about 23 min of Playwright time on one worker), so the job limit is 50 min and the Playwright step's 40. Other `dev` jobs may queue. A `dev` push and a promotion PR at the same time hold both runners; this is accepted because promotion PRs are rare.
- The `ci:run-web-e2e` label is retired, and this lane no longer reads the `LUMOGIS_WEB_SMOKE_*` secrets (`web-e2e-ollama.yml` still does, so they stay for now). Local `make web-e2e-prove` against an already-claimed stack keeps working without `LUMOGIS_E2E_FRESH_STACK`.
- A new spec with a new gate must be provided for by the lane or added to the allowed-skip list with a reason.
- The public export rewrites the runner to `ubuntu-latest`; every step that only a GitHub-hosted runner needs is guarded with `runner.environment == 'github-hosted'`. Generated credentials mean the public copy needs no secrets.
- Supersedes ADR 064's triggers, label gate, runner and secret handling. Its slim allowlist (no Ollama, `GRAPH_MODE=disabled`) stays.

## Revisit conditions

- The job exceeds **30 min** on three consecutive `dev` runs → adopt the `@journey` split (fast set on push, rest on PRs into `main` + nightly).
- Runs on the real runner, with the long-lived stack and a concurrent `ci.yml` stack job up, show a non-lane OOM kill, under ~500 MB available, or memory pressure (`full avg10`) over 10 → move the lane to `ubuntu-latest`.
- A setup-page regression at 1280 px slips through → add the second-stack claim at 1280.
- LUM-894 ships a shared isolated-stack helper → switch this lane to it.
- The runner moves off the shared daemon (per-runner VMs) → fixed ports become acceptable again; keep Docker-assigned ports anyway unless they cost something.

## Status history
- 2026-11-23: Draft created by /explore
- 2026-11-23: Revised during /review-plan --arbitrate R1: a push always runs (a diff gate with cancel-in-progress could skip untested commits); CI-only project prefix, ownership label and memory caps; no embedder on the lane (document sharing skipped, isolation rows seeded); allowlist keyed by spec; both runners may be busy; smoke secrets retired from this lane only.
- 2026-11-23: Finalised by /verify-plan — implementation confirmed the decision. Memory caps were set from sampled peaks (orchestrator 1 GiB, Postgres and Qdrant 512 MiB, Caddy and stack-control 256 MiB, Lumogis Web 128 MiB). The measured Playwright time triggered the plan's longer limits (job 50 min, Playwright step 40). The new chat spec found a real bug (clicking Stop sent the message again, because Stop and Send were one reused `<button>` node); verification fixed it in `ChatComposer.tsx` with a `key` per button, so no allowlist entry is needed for it. Still open at finalisation: the first run on the real self-hosted runner (it needs a push), which also takes the concurrent-load memory measurement behind the `ubuntu-latest` revisit condition.
- 2026-12-03: Re-verified by /verify-plan after the cycle 2 merge. The lane has run on every `dev` push on the self-hosted runner: five of six runs green (304–332 passed, every skip allowlisted, the claim and the member seed ran, the admin and two-member specs ran). Both runner revisit conditions have fired once. On 2026-12-01 (run 46629810259) a host OOM killed the lane first, as `oom_score_adj: 500` intends, and then the live dev stack's Ollama (5.2 GB resident): a non-lane OOM kill. And the job took 33–37 min on five consecutive `dev` runs, over the 30 min trigger for the `@journey` split, with the Playwright step at 32–36 min against its 40 min limit. The decisions those conditions call for are open: the runner on LUM-1025, the split in LUM-1011's Later section.
