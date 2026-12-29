# Testing and CI for contributors

How to run the tests, and what a pull request is checked against. Set up your environment first: [CONTRIBUTING.md](../../CONTRIBUTING.md#development-setup). The wider test strategy is in [automated-test-strategy.md](../testing/automated-test-strategy.md).

## Unit tests and lint (local venv)

Install the CI-equivalent dependencies into an activated venv ([CONTRIBUTING.md](../../CONTRIBUTING.md#running-tests-local-venv)), then:

```bash
make test       # orchestrator + stack-control unit tests, no Docker needed
make test-list  # inventory of all suites
make debug      # fast local chain with a summary and logs (see scripts/debug/README.md)
make lint       # ruff check + format check
```

Unit tests use mock adapters (`orchestrator/tests/conftest.py`), so no services need to be running. `python -m pip install -r orchestrator/requirements-test.txt` is a lighter install for orchestrator unit tests only: it does not match CI and does not cover stack-control or `make lint`.

Optional pre-commit hooks run ruff before each commit (`.pre-commit-config.yaml` pins the version):

```bash
pip install pre-commit   # or: pipx install pre-commit
pre-commit install
```

## Docker only, no local venv

The orchestrator **runtime** image does not include pytest. Use **`make compose-test`**: it runs `pip install -q -r orchestrator/requirements-dev.txt` inside the container, then `python -m pytest` against the mounted repo (see the `Makefile`). Do **not** use `docker compose run orchestrator pytest` — pytest may be missing.

```bash
make compose-test-stack-control   # stack-control unit tests via Compose — Docker only
```

Stack-control unit tests are included in **`make test`** when you have a host venv. Use **`make compose-test-stack-control`** when you lack local pytest or after changes to **`stack-control/`** or its Compose volume mount (no running stack required).

For ad hoc single files in the container, use the same pattern the Makefile uses:

```bash
docker compose run --rm -w /project/orchestrator orchestrator sh -c \
  "pip install -q -r requirements-dev.txt && python -m pytest tests/path/to/test_foo.py -q"
```

Other compose targets: `make compose-lint`, `make compose-test-stack-control`, `make compose-test-integration` (see the `Makefile`).

## The offline test environment (Docker only)

`scripts/test-env.sh` runs any command in a clean, offline environment. It needs Docker and nothing else: no host venv and no `node_modules`.

```bash
scripts/test-env.sh run --tier 1 -- make test
```

```bash
scripts/test-env.sh run --tier 2 -- bash -c 'cd orchestrator && python -m pytest tests/integration -q -rs'
```

- **Tier 1** runs the command in the test-runner image (`docker/test-runner/Dockerfile`) with **no network**. It covers `make test`, `make lint`, `make test-kg`, `make test-lumogis-mcp`, `cd clients/lumogis-web && npm run codegen:check`, and `make web-test`, `make web-lint` and `make web-codegen web-build` (the build needs the generated client, as in CI). The image holds dependencies only. Your worktree is mounted at its own path and the command runs as you.
- **Tier 2** adds throwaway databases (`docker/test-env/compose.dbs.yml`): Postgres 16.8 with `postgres/init.sql` and every migration applied, Qdrant, and FalkorDB. They sit on an internal network with no host ports, keep their data in tmpfs, and are removed when the command ends, even when it fails. The command sees `POSTGRES_*`, `LUMOGIS_INTEGRATION_POSTGRES_DSN`, `QDRANT_URL` and `FALKORDB_URL`, and runs with `LUMOGIS_REQUIRE_INTEGRATION_DB=1`, so the modules that use the integration-database guard (`orchestrator/tests/integration/_pgguard.py`) fail instead of skipping when a backend is unreachable. Some live modules still call `pytest.skip` themselves; the `integration lane` line at the end of the run counts what skipped.
- **`--tier auto`** (the default) picks tier 2 when the command is `make test` (it collects `orchestrator/tests/integration`) or mentions integration tests, or when your diff against `origin/dev` touches a path in `docker/test-env/tier2-paths.txt`. Otherwise it picks tier 1. Run `scripts/test-env.sh tier` to see the choice and the reason.
- **Fixtures.** `--with home-assistant` adds a throwaway Home Assistant Core (pinned, offline) to the tier-2 project, with a fixed house: `light.porch`, `light.hallway`, `light.kitchen`, `lock.front_door`, `alarm_control_panel.house_alarm` (test code `0000`), `switch.garage_door_opener` and `script.leave_home`, which reaches the lock and the alarm. Last night (18:00 to 06:00 in `LUMOGIS_TEST_HA_TZ`, default `Asia/Kolkata`) is replayed into its history and logbook relative to the run, and a Frigate stub serves the same night's events. Home Assistant records every call that could operate the lock, the alarm or the garage in `sensor.lumogis_test_off_limits_calls`, so a test can prove that none happened. A preparation step creates an owner token and a non-admin user token at start-up; the command gets them, the URLs and the zone through the environment only (`LUMOGIS_TEST_HA_URL`, `LUMOGIS_TEST_HA_TOKEN`, `LUMOGIS_TEST_HA_USER_TOKEN`, `LUMOGIS_TEST_FRIGATE_URL`, `LUMOGIS_TEST_HA_TZ`), and nothing is published on a host port. The fixture is added when you pass `--with home-assistant` or when your diff touches a path in `docker/test-env/ha-paths.txt`, never because the command names it; `--with none` turns the automatic choice off. `make test-env-home-assistant` runs its smoke test, and `scripts/test-env.sh fixtures` shows the choice. The first run pulls the Home Assistant image (about 1 GB).

The first run builds the image, which is the only step that uses the network. The tag is a hash of the requirements files, the web lockfile and the Dockerfile, so the image rebuilds only when one of them changes. Shortcuts: `make test-env-build`, `make test-env-test`, `make test-env-integration`. If a run is killed hard, `scripts/test-env.sh gc` lists leftover tier-2 projects and `gc --apply` removes them.

## Integration tests

Integration tests live in `tests/integration/` and run against the live Docker stack with `httpx` and `pytest`:

```bash
docker compose up -d
make test-integration        # make test-integration-full includes the slow cases
make compose-test            # the unit tests in a container
```

They cover the pipeline from ingest through search, entity extraction, session memory, signals, routines, the audit log, feedback and export. Run the targets that match your change: `make compose-test-integration` after HTTP or API work, `make compose-test-backup` after backup sidecar changes, `make test-kg` for the knowledge graph service.

**New behaviour:** add tests at the right layer (unit for pure logic, integration when the HTTP stack matters, web tests for client regressions). Never commit secret values.

## Lumogis Web

```bash
make web-test    # unit tests
make web-lint
make web-build
```

### Browser tests

`make web-e2e-prove` runs the Playwright suite against a stack. `LUMOGIS_E2E_SUITE=journey` runs the core journeys only; `full` is the default. CI runs it against a **fresh** stack without Ollama, so no real-model tests run there and no documents are indexed. The stack steps (credentials, build, start, readiness, the run, diagnostics, teardown) live in `.github/scripts/web-e2e-stack.sh`, which CI calls and a local run can call too; `LUMOGIS_E2E_EXTRA_SPECS` adds spec files to the journey set.

The script also makes throwaway web push keys and starts an invented push service. Against any other stack, `signout-push-live.spec.ts` skips.

To run the browser suite as CI does, start from the repository root (a stack of your own, on its own project name):

```bash
export COMPOSE_PROJECT_NAME=lumogis-web-e2e-local
bash .github/scripts/web-e2e-stack.sh up --env-out /tmp/web-e2e.env
bash .github/scripts/web-e2e-stack.sh run --env-in /tmp/web-e2e.env --suite full
bash .github/scripts/web-e2e-stack.sh summary
bash .github/scripts/web-e2e-stack.sh down; rm -f /tmp/web-e2e.env
```

The test and CI compose files are in [`tests/compose/`](../../tests/compose/README.md). A `.env` that you (or a test target) copied from `config/test.env.example` before they moved there names the old paths: copy the example again.

The same commands work next to a household stack: the ports are Docker-assigned and the project name is yours. **`LUMOGIS_E2E_FRESH_STACK=1`** means "this stack is unclaimed: claim it and add the member first"; without it (a stack you have already claimed) the setup projects skip or are idempotent.

### Optional: Ollama model tests

The default browser run does not start Ollama. To exercise real model pull and delete through Lumogis Web, start the **full** stack (`docker compose up -d`, including the `ollama` service) and run `make web-e2e-ollama-prove`.

| Variable | Required | Purpose |
| --- | --- | --- |
| `LUMOGIS_WEB_SMOKE_EMAIL` / `LUMOGIS_WEB_SMOKE_PASSWORD` | yes | An admin account (password of 12 characters or more) |
| `LUMOGIS_E2E_EXPECT_ADMIN` | yes (`1`) | Same gate as the other admin tests |
| `LUMOGIS_E2E_EXPECT_OLLAMA` | yes (`1`) | Enables `admin_ollama_mutations.spec.ts` (skipped when unset). Set it too for a whole-suite run on a stack with a chat model: the chat specs then expect the model picker |
| `LUMOGIS_E2E_OLLAMA_PULL_MODEL` | no | Throwaway model to pull (default `tinyllama:1.1b`) |
| `PLAYWRIGHT_BASE_URL` | no | The Caddy front door (default `http://127.0.0.1`) |

The test pulls and then deletes only that throwaway model.

## What a pull request is checked against

- Lint and unit tests for the orchestrator and stack-control (`.github/workflows/ci.yml`), with path-gated Docker jobs such as the doctor and backup integration tests.
- The OpenAPI snapshot, generated web types and breaking-change check (below).
- The changelog check (below).
- Browser tests on pull requests that touch the web, Core, compose or Caddy files. A pull request from a fork starts that stack too, on GitHub's machines. There the full suite runs in three shards (`LUMOGIS_E2E_SHARD=1/3`), and `e2e-ok` is the one result.

Describe in the pull request what you ran.

## OpenAPI snapshot and the Web typed client

When you add or rename `/api/v1/*` routes, refresh the committed snapshot in the **same pull request** (CI and `make openapi-check` fail on drift):

```bash
cd orchestrator && python -m scripts.dump_openapi --pretty --sort-keys \
  --out ../clients/lumogis-web/openapi.snapshot.json
```

The script loads the app without a running orchestrator. `make web-codegen` regenerates `clients/lumogis-web/src/api/generated/openapi.d.ts` from the committed snapshot. `make openapi-check` (alias of `make web-codegen-check`) compares the snapshot with a fresh dump, offline. See [`clients/lumogis-web/README.md`](../../clients/lumogis-web/README.md) for the live-pull option.

CI also runs [oasdiff](https://github.com/oasdiff/oasdiff) on the snapshot and fails a pull request into a release branch on a breaking or potentially breaking change (a push, or a pull request into `dev`, only lists it) ([ADR 060](../decisions/060-lum-302-openapi-breaking-change-classifier.md)). If your change has to break the contract, say why in the pull request; do not add an oasdiff ignore file without a reviewer's agreement.

To run it locally you need **Go 1.26+** and the pinned CLI, `go install github.com/oasdiff/oasdiff@v1.15.2` (the same pin as `ci.yml`), then:

```bash
make openapi-breaking-check   # OPENAPI_BREAKING_BASE_REF=origin/main picks the base
```

Without `oasdiff` on your `PATH` the target stops (exit 2) and prints the install command. CI is the binding check.

## Changelog

If your change touches product paths, `CHANGELOG.md` needs a line under `[Unreleased]`. Check before you push with `make changelog-check`; see [CONTRIBUTING.md](../../CONTRIBUTING.md#changelog).

## Changed-line coverage (advisory)

CI **reports** test coverage of the lines your pull request changes, using `diff-cover`. It does not fail the job.

- It runs on pull requests only, and measures `orchestrator/` and `stack-control/`. Uncovered changed lines are printed in the job log.
- **Exempt** from the report: `*/migrations/*`, `*/alembic/*` (database migrations), `*/generated/*` (generated code) and `*/vendor/*`. To exempt another path, add an `--exclude` pattern to the report step in [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) and note it here.
- Locally: `pip install -r orchestrator/requirements-dev.txt`, run a suite with `--cov=. --cov-report=lcov:cov.lcov`, then `diff-cover cov.lcov --compare-branch origin/main --show-uncovered`.
