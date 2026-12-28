# Test and CI compose files

The compose files in this folder are for testing, CI and release checks. The files for running Lumogis stay at the repository root.

## How to use them

- **Merged files** go after `docker-compose.yml`, which sets the project directory to the repository root. Their relative paths are therefore written from the root. Run them from the root, for example:

  ```bash
  docker compose -f docker-compose.yml -f tests/compose/docker-compose.test-doctor.yml config
  ```

- **Standalone files** are used on their own. Pass `--project-directory .` from the repository root, or Compose resolves their paths inside this folder and does not read the root `.env`:

  ```bash
  docker compose --project-directory . -f tests/compose/docker-compose.paperless-test.yml config
  ```

- No file here uses `include:`. List `docker-compose.yml` first at the caller instead.

## Merged files

| File | Purpose | Run by |
| --- | --- | --- |
| `tests/compose/docker-compose.test.yml` | Pins Core to the test environment, publishes Postgres for host tests | release-candidate targets, `scripts/integration-public-rc.sh`, seed scripts |
| `tests/compose/docker-compose.public-rc-stack.yml` | Full release-candidate stack; merge after the test file | same as above, `make compose-policy-check-egress` |
| `tests/compose/docker-compose.test-doctor.yml` | Stack for the doctor check | `make compose-test-doctor`, `ci.yml` |
| `tests/compose/docker-compose.web-e2e-ci.yml` | Slim browser-test stack, no Ollama | `web-e2e.yml` (through `.github/scripts/web-e2e-stack.sh`) |
| `tests/compose/docker-compose.web-e2e-fresh.yml` | Makes the browser-test stack fresh and isolated, and adds an invented web push service (`fake_push_service.py`); merge after the slim file | `web-e2e.yml` (through `.github/scripts/web-e2e-stack.sh`) |
| `tests/compose/docker-compose.web-e2e-ollama-ci.yml` | Browser-test stack with Ollama | `web-e2e-ollama.yml` |
| `tests/compose/docker-compose.backup-roundtrip.yml` | Backup and restore round trip | `scripts/integration-backup-roundtrip.sh`, `ci.yml` |
| `tests/compose/docker-compose.backup-roundtrip.falkordb.yml` | The FalkorDB half of the round trip | same as above |
| `tests/compose/docker-compose.parity.yml` | Graph parity stack | `make test-graph-parity` |
| `tests/compose/docker-compose.parity-graph.yml` | Service-mode additions for graph parity; merge after `docker-compose.graph.yml` | `make test-graph-parity` |

## Compose policy fixtures

Read by `scripts/check_compose_policy.py`, never started. Most are meant to be rejected.

| File | Purpose | Run by |
| --- | --- | --- |
| `tests/compose/docker-compose.test-policy-adversarial.yml` | Forbidden environment value | `make compose-policy-check-adversarial` |
| `tests/compose/docker-compose.test-policy-adversarial-envfile.yml` | Forbidden `env_file` | `make compose-policy-check-adversarial-envfile` |
| `tests/compose/docker-compose.test-policy-community-capability.yml` | Community capability holding credentials | `make compose-policy-check-community` |
| `tests/compose/docker-compose.test-policy-community-egress-violation.yml` | Community capability with open egress | `make compose-policy-check-egress` |
| `tests/compose/docker-compose.test-policy-name-squat.yml` | Overlay reusing a trusted service name | `make compose-policy-check-name-squat` |

## Standalone files

| File | Purpose | Run by |
| --- | --- | --- |
| `tests/compose/docker-compose.paperless-test.yml` | Live paperless-ngx fixture | `make compose-test-paperless` |
| `tests/compose/docker-compose.egress-containment-test.yml` | Egress containment proof | `make egress-containment-test` |
| `tests/compose/docker-compose.egress-guard-test.yml` | In-process egress guard proof | `make egress-guard-test` |
| `tests/compose/docker-compose.egress-imap-test.yml` | Mail egress proof | `make egress-imap-test` |
| `tests/compose/docker-compose.mock-capability.yml` | Mock second capability. Standalone when run alone, merged after `docker-compose.yml` in the policy check | `make compose-policy-check`, `services/lumogis-mock-capability/README.md` |
