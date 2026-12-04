# ADR-305: The browser-test lane stays self-hosted under a memory watchdog; core journeys on push, the full suite nightly
**Status:** Finalised
**Created:** 2026-12-03
**Last updated:** 2026-12-03
**Decided by:** Thomas (LUM-1025 runner decision, 2026-12-03); as-shipped implementation (retrospective)
**Finalised by:** /record-retro 2026-12-03 (claude-opus-5-5)
**Linear:** [LUM-1025](https://linear.app/lumogis/issue/LUM-1025/p1-run-the-web-e2e-lane-once-on-the-self-hosted-runner-and-measure)
**Plan:** none. This shipped as the decision for LUM-1025, a P1 child of the LUM-1011 plan.
**Exploration:** `.cursor/explorations/web_e2e_runner_watchdog_split_retro.md`
**Draft mirror:** `.cursor/adrs/web_e2e_runner_watchdog_split.md`
**Amends:** [ADR 284](284-lum-1011-browser-tests-every-push.md) (runner revisit outcome, suite split, triggers)

## Context

ADR 284 put the Playwright lane on the self-hosted runner. It set two revisit conditions: a non-lane OOM kill moves the lane to `ubuntu-latest`, and a job over 30 min on three consecutive `dev` runs adopts the `@journey` split. Both fired.

- **The OOM kill:** on 2026-12-01 (run 46629810259) the start-of-job preflight saw 5,936 MB available. About 25 min into Playwright the household stack on the same host loaded its 5.2 GB Ollama model. The kernel OOM-killed the lane and then that Ollama.
- **The time:** jobs took 33–37 min on five consecutive runs, with the Playwright step at 32–36 min against a 40 min limit.

LUM-1025 asked for the runner decision.

## Decision

The lane stays on the self-hosted runner. The Playwright step runs under `.github/scripts/run-with-memory-watchdog.sh`, which works like this:

- It samples `MemAvailable` and `/proc/pressure/memory` `full avg10` every 2 s.
- At under 500 MB, or pressure of 10 or more, for two samples in a row (ADR 284's limits), it kills this run's Compose project (`docker compose kill`) and Playwright's process group.
- It then fails the step (exit 3) with an `::error::` that names the reason.
- Every run records its lowest available memory and highest pressure in the job summary.

The suite is split by `LUMOGIS_E2E_SUITE`:

- **`journey`** runs on every push to `dev`: `JOURNEY_SPECS` in `clients/lumogis-web/playwright.config.ts`, about 10 min. The set covers first run, sign-in and sign-out, chat, documents, search, invite, member isolation, settings and admin.
- **`full`** runs on PRs into `main`, by hand (`workflow_dispatch` input `suite`), and nightly. `web-e2e-nightly.yml` dispatches `web-e2e.yml --ref dev -f suite=full` at 02:17 UTC, unless `dev`'s head has already passed a full run.

The set is chosen by file `testMatch` on the two `chromium` projects; the setup projects always run. The suite is part of `run-name` and of the concurrency group, so a push never cancels a nightly run.

## Alternatives Considered

- **Move to `ubuntu-latest` (ADR 284's named fallback):** not chosen. Each run gains about 7.5 min (disk cleanup and a cold build) and spends GitHub Free minutes; the private repo used 64 hosted minutes in November 2026. The household-stack risk is handled by the watchdog instead.
- **A start-of-job guard that waits until no model is loaded:** rejected. It would not have caught the observed kill, because the model loaded mid-run.
- **Keep the whole suite on every push and raise the limits:** rejected. About 35–43 min per push, and the time keeps growing with each new spec.
- **`--grep @journey` tags:** rejected. The tag filter would also drop the setup dependency projects; a central file list is simpler to review.
- **A schedule inside `web-e2e.yml`:** rejected. GitHub runs schedules only from the default branch (`main`), so the nightly would test `main`'s workflow against a checkout. A dispatcher runs `dev`'s own workflow.

## Consequences

- A push proves the core journeys in about 11 min. Other specs are proven nightly and on the PR into `main`, so a regression there is found within a day.
- When another stack on the host takes the memory, the lane goes red with a stated reason, and a re-run is the fix. The household stack is no longer OOM-killed by the lane.
- The nightly starts once `web-e2e-nightly.yml` reaches `main`. In a repository with no `dev` branch, the dispatcher does nothing.
- A new spec joins `JOURNEY_SPECS` only if it proves a journey a household cannot do without. A missing file named there fails the config load.
- `web-e2e` cannot be a required check yet: branch protection needs GitHub Pro or Team on a private repository. It is parked in LUM-894.

## Revisit conditions

- The watchdog trips on more than about one push run in five over two weeks → reconsider `ubuntu-latest`, or reserve memory on the host.
- The journey set's Playwright step goes over 15 min → trim `JOURNEY_SPECS`.
- The full suite's Playwright step reaches 38 min against its 40 min limit → split it into two jobs, or raise the limits.
- The organisation moves to GitHub Pro or Team → make `web-e2e` a required check for PRs into `main`.
- LUM-894 layer 3 ships a shared stack helper and lock → move the lane onto it.

## Linear linkage (Product OS)

- **Existing issue:** LUM-1025 (Done 2026-12-03); parent LUM-1011 (Done); LUM-864 (Done).
- **New issue needed:** no. The follow-ups are in LUM-894's Later section.
- **Historical evidence only:** no.

## Testing retrospective

- **Added:** `.github/scripts/test-run-with-memory-watchdog.sh` (six cases), run in `ci.yml` with shellcheck.
- **Green in CI on the self-hosted runner:**
  - the journey set, run 47028092568: 113 passed, 2 flaky, 9m55s;
  - the full suite, run 47029730777: 341 passed, 12 skipped (all on the allowlist), 1 flaky, 34m28s.
- **The full list** is the same 353 tests as before (diffed with `playwright test --list`).
- **Gaps:**
  - the watchdog's trip path is proven against fake `/proc` files only;
  - the scheduled nightly has not run yet.

## Status history
- 2026-12-03: Finalised by /record-retro (retrospective). Decision by Thomas on LUM-1025; shipped in `3eb2a2f5`, merged into `dev` as `ce3c76b0`.
