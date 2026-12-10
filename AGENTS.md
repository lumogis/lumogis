# AGENTS.md

Instructions for coding agents (and a quick map for people) working in this repository.

## What this repository is

Lumogis is a self-hosted, local-first, privacy-first household knowledge base: documents, chats and notes stay on the household's own hardware. It is licensed **AGPL-3.0-only** ([`LICENSE`](LICENSE)); copyright Proptagon Pty Ltd ([`NOTICE`](NOTICE)).
Contributions need the Contributor Licence Agreement, version 2.0 ([`CONTRIBUTING.md`](CONTRIBUTING.md)).

## Repository map

| Path | What is there |
| --- | --- |
| `orchestrator/` | Core: the FastAPI application, services, ports, adapters |
| `clients/lumogis-web/` | Lumogis Web, the household web app |
| `clients/lumogis-search/` | Lumogis Search, the desktop memory-search overlay |
| `services/lumogis-graph/` | The optional knowledge graph service |
| `stack-control/` | Internal helper that restarts and updates containers |
| `docker/`, `docker-compose*.yml` | Images, the Caddy edge and the Compose stack with its overlays |
| `postgres/` | Database schema and migrations |
| `mcp-servers/` | MCP server implementations |
| `scripts/`, `config/` | Tooling and configuration templates |
| `tests/` | Integration tests and test Compose files |
| `docs/` | Documentation and decision records |

## Set up and test

Set up a venv as described in [`CONTRIBUTING.md`](CONTRIBUTING.md), then:

| Goal | Command |
| --- | --- |
| Unit tests | `make test` |
| The same with Docker only, offline | `scripts/test-env.sh run --tier 1 -- make test` |
| Lint | `make lint` |
| Web unit tests | `make web-test` |
| Browser tests (Docker) | `make web-e2e-prove` |
| Unit tests in a container | `make compose-test` |
| API contract check | `make openapi-check` |

The local stack is `cp .env.example .env && docker compose up -d`; it builds the images from your checkout. Integration tests, browser tests and CI checks are explained in [`docs/development/testing.md`](docs/development/testing.md).

## Guardrails

- **No secrets.** Never commit keys, tokens, passwords or a real `.env`.
- **Services never import concrete adapters.** They use the Protocols in `orchestrator/ports/`; `config.py` builds the adapters.
- **SQL is parameterised.** Never put a value into a query by string formatting.
- **Keep members apart.** Pass `user_id` through every read and write, and use the existing visibility rules. Tool handlers take a keyword-only `user_id`.
- **Writes respect Ask/Do.** An action or tool that changes something goes through the permission check.
- **Outbound connections** are listed in [`TELEMETRY.md`](TELEMETRY.md); a change that adds one updates it.
- **Only cite paths that exist in this checkout.** Do not invent files, commands or trackers.
- **Add a line to `CHANGELOG.md`** under `[Unreleased]` for anything a user can notice.
- **Show your evidence.** Do not report a check as passing without having run it.

## Where to read

- [`ARCHITECTURE.md`](ARCHITECTURE.md): how the parts fit together
- [`docs/extending/`](docs/extending/): extractors, Core extension points and capability services
- [`docs/development/testing.md`](docs/development/testing.md): tests and CI
- [`docs/capabilities.md`](docs/capabilities.md): what Lumogis does today
- [`CHANGELOG.md`](CHANGELOG.md): what changed
- [`docs/decisions/`](docs/decisions/): architecture decision records
- [`SECURITY.md`](SECURITY.md): report vulnerabilities privately, never in a public issue
