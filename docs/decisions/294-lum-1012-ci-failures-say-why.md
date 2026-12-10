# ADR-294: CI failures say why — smoke verdict in the log, name-service results, a name-service watch, per-run backup lane
**Status:** Finalised
**Created:** 2026-11-24
**Last updated:** 2026-11-24 (finalised by verification)
**Decided by:** claude-opus-5-5 (exploration (LUM-1012))

## Context

On 20 Nov 2026, three public "Release assets" runs failed, and each said only "exit code 1". `release_smoke.py summary` writes its verdict only to `$GITHUB_STEP_SUMMARY`, which cannot be read through the API or in `--log-failed`. `ctx.wait` timeouts report `last=False`.

One run failed on a secure-address timeout that people read as a name-service outage. The run artefacts show six CI-scope registrations that UTC day before the failure. Six is the Worker's `CI_DAILY_CAP`, and the Worker answers a capped registration with `503 budget_exhausted`. Core maps every 5xx to `worker_unreachable`, so through Core an outage and our own CI cap look identical. A later pass that day does not fit the cap. The Worker keeps no logs, so the cause cannot be settled after the fact.

The private `backup-integration` failures on 20 Nov were one event. A `dev` run and a `main` run used the same compose project `lumogis-test-backup`, at the same time, on two self-hosted runners that share one Docker daemon, and each tore down the other. The 15 Nov failure was a real bug, fixed by `69c4c7b3`.

The constraints:

- Core's 503 handling stays as it is.
- The smoke's checks stay as they are; only the reporting changes.
- No household or user data goes into an alert.
- The shared daemon is never pruned (LUM-788 and LUM-1011 conventions).

## Decision

1. **The smoke summary reports in the log.** `summary()` prints every failed check and the verdict to stdout, and emits one escaped `::error` per failed required check (at most 8, then an "and N more" line, leaving one slot of GitHub's per-step limit for the runner's own line).
2. **Timeouts report their last state.** `ctx.wait` timeouts say `last seen: …`, from a falsy `Pending(why)` value returned by predicates. Secure address reports `state`, `error_code` and `retry_after`.
3. **A name-service problem gets its own result.** When the secure-address wait times out, the smoke probes the name service directly with the `check_home_dns_registration.py` request and the **CI** value (no household created; the Worker checks the value before key material, so the probe cannot spend the CI cap). It asks the Worker Core was configured for (Core's `LUMOGIS_HOME_DNS_URL`), and retries once after 5 s when the answer is "unavailable". It records a separate required check, **`NAME-SERVICE`**, whose detail always ends with Core's last state (`| last seen: state=… error_code=…`):
   - "refuses the CI registration value" when the probe gets `403 registration_forbidden` (a fact, whatever Core shows);
   - "unavailable (HTTP n)" when the probe gets 5xx, 429 or cannot connect **and** Core's error code is one the name service causes (`worker_unreachable`, `registration_rate_limited`, `service_full`, `budget_exhausted`). With a Lumogis-side code, SECURE-ADDRESS fails with its own state instead;
   - "no certificate budget for this household" when the probe is accepted and Core shows `budget_exhausted` (the Worker's own answer);
   - "most likely its CI budget for test registrations is used up (inferred from outside Core, not proven)" when the probe is accepted and Core is stuck at `registering` / `worker_unreachable`. Core raises that code for its own network errors too, so this message never says "not a Lumogis bug".

   SECURE-ADDRESS then reads `na`. The public message names no caps, repository or runbook.
4. **An hourly watch runs where the service lives.** A scheduled workflow in **`lumogis-cloud`** (private) probes `GET /healthz` and `POST /register {}`, expecting `403 registration_forbidden` or `429 rate_limited`. That proves the Worker runs, routes and uses KV; it does **not** prove the registration secrets (no secrets also answers `403`), which the release smoke and `make check-home-dns-registration` cover. It tries three times before failing, and the alert is GitHub's failed-run email (no de-duplication, no recovery mail). The probe sends no value, key or address, and the log carries only status codes. A dispatch URL must be a dotted hostname, not an IP literal.
5. **The backup lane runs on a per-run project, in the LUM-1011 shape:**
   - CI project `lumogis-ci-backup-<run_id>-<attempt>` (from `BACKUP_ROUNDTRIP_PROJECT`, never from `COMPOSE_PROJECT_NAME`; the name guard runs before the EXIT trap);
   - no host ports, memory caps and `oom_score_adj: 500` (overlays `docker-compose.backup-roundtrip.yml` and `docker-compose.backup-roundtrip.falkordb.yml`, applied on every run, with the lane label), plus a `MemAvailable` preflight in CI;
   - `up --wait --wait-timeout` with logs from every service of the project;
   - a real wipe: `compose down` (no `-v`) before a checked `docker volume rm` (Docker refuses to remove a volume a stopped container still holds, so the old `stop` + `rm || true` was a silent no-op), then the stores and the workspace asserted empty before the restore;
   - graph reads that fail unless the reply is a well-formed result set (`redis-cli` exits 0 on a FalkorDB error);
   - an `if: always()` teardown step, because a cancelled run's EXIT trap is killed within seconds;
   - one shared script, `.github/scripts/sweep-stale-ci-stacks.sh`, extracted from the web-e2e lane: a stale-stack sweep by prefix, `=ci` label and age over 135 min (the backstop), and a `--teardown` mode for one project (the mechanism), both with exact per-run image-tag removal;
   - no prune.

## Implementation notes (verification 2026-11-24)

The implementation matches the decision. Four details differ from the plan's sketch, each with the intent kept:

- **Probe URL order.** The smoke asks the name service at the runner's `LUMOGIS_HOME_DNS_URL` first, then the install's `.env`, then the default. That is the order Compose itself uses: `docker-compose.yml` sets `LUMOGIS_HOME_DNS_URL: ${LUMOGIS_HOME_DNS_URL:-…}`, and the shell beats `.env` in that interpolation, so the probe reaches the Worker that Core was given. Pinned by `test_secure_flow_probe_url_follows_compose_precedence`.
- **Memory numbers are measured.** Five round trips sampled peaks of falkordb 182, qdrant 118, postgres 69 and backup 12 MiB, so the CI preflight needs 1280 MB (not the 2048 MB starting value) and the FalkorDB cap is 768m. The orchestrator only runs one-off containers here and keeps LUM-1011's 1g cap. The numbers are in the `docker-compose.backup-roundtrip.yml` header.
- **`wait_models_ready`** treats HTTP 404 (a Core without the route) as nothing to wait for; any other non-200 answer is `Pending`.
- **The sweep fails safe on an unreadable timestamp.** The LUM-1011 inline step treated a `Created` it could not parse as epoch 0, which reads as stale and deletes the project. The shared script treats it as new and keeps it (contract case S17).

The honest wipe passed first time: the old no-op hid no restore bug.

## Alternatives Considered

- `cat` of the step summary in YAML: no email annotation, and harder to test.
- The full table on stdout: too noisy for an email.
- A `describe` callable on `wait`: doubles the API calls.
- **A Worker `GET /ci/budget` pre-check:** precise and fast, but it widens the scope into the Worker. Kept as Later.
- **Core logging the Worker's status:** the issue keeps Core's 503 path unchanged.
- **A public scheduled workflow:** a red run is publicly visible, every change needs an export, and public scheduled workflows are disabled after about 60 days without activity. This is the fallback if private minutes are tight.
- A dev-host systemd timer: it dies with the VM and has no alert channel.
- An uptime vendor: a new account that sees only the static `/healthz`.
- Cloudflare Notifications: no Workers error-rate alert on the free plan.
- A serialising concurrency group for the backup lane: misses local and agent runs, and a pending `main` job can be cancelled silently.
- Retries: hide the race.

## Consequences

**Easier:**

- A failed release email names the check and the reason.
- An outside name-service problem is labelled as outside Lumogis.
- A real outage pages within about an hour.
- Backup runs on `dev` and `main` can run side by side.
- A dead service fails loudly instead of passing as empty.

**Harder:**

- The release smoke now depends on one probe request (one of the 20-per-hour per-IP `/register` slots).
- The CI-budget message is an inference until the Worker exposes its budget.
- Two concurrent backup stacks raise peak memory on the shared runner host (estimated 1–1.5 GB, measured during implementation; caps bound it at 3 GB per stack; relevant to LUM-1025).
- The honest wipe may expose a real restore bug that the no-op hid.
- Private Actions minutes rise by about 720 a month at an hourly cadence.

**Future chunks must know:**

- `NAME-SERVICE` is a smoke result id.
- The `lumogis-ci-backup-` prefix and its lane label are reserved for CI.
- A new CI lane on the shared daemon uses the same convention: per-run project, `org.lumogis.<lane>=ci|local` label, memory caps, the shared sweep script and an `always()` teardown.
- This amends ADR 257's "Known gaps" for `backup-integration` (fixed ports across refs); `doctor-integration` keeps the gap, with an in-code note.
- The watch's failure email goes to whoever last edited its `cron` line.

## Revisit conditions

- A second release run is refused by the CI cap → add the Worker `GET /ci/budget` pre-check and/or raise `CI_DAILY_CAP` (the weekly cap stays the Let's Encrypt guard: `FIRST_CERT_BUDGET + CI_WEEKLY_CAP ≤ 47`).
- Private Actions minutes approach the org allowance → move the watch to the public repo (with a repository guard), or to every 2 hours.
- Core starts exposing the Worker's HTTP status or error code in the admin status (for example via LUM-1020 work) → the smoke reads it instead of probing, and the inference goes away.
- LUM-894's test-runner image or throwaway databases land → re-check whether the backup lane should use them instead of a compose project.
- GitHub's annotation limits are documented differently → adjust the 8-line cap.

## Status history

- 2026-11-24: Draft created in exploration
- 2026-11-24: Revised during plan review (round 1) — aligned with the plan's decisions D1 (the probe sends the CI value), D2 (the sweep is extracted into a shared script), D3 (`down` before the checked wipe), D5 (two overlays, always applied) and D8 (no numbers or private names in public text); added from the R1 critique: an `always()` teardown step and `--teardown` mode (cancelled runs leaked stacks), memory caps + `oom_score_adj` + preflight, the classifier narrowed to Core error codes the name service causes with the last state always kept, one probe retry, the inference no longer called "not a Lumogis bug", and the watch's claim about the secrets binding corrected.
- 2026-11-24: Finalised by verification — implementation confirmed decision (four details recorded under Implementation notes); amends ADR 257's Known gaps for `backup-integration`
- 2026-12-07: References reworded for the public tree (no change to the decision).
