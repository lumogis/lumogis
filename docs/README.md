# Documentation Index

> **Using Lumogis?** Start at [`help.md`](help.md). This page indexes the documentation for operators and contributors.

## Canonical docs

- [`LUMOGIS_REFERENCE_MANUAL.md`](LUMOGIS_REFERENCE_MANUAL.md) — consolidated operator and contributor reference
- [`capabilities.md`](capabilities.md) — shipped capability narrative
- [Repository root `README.md`](../README.md) — product overview and quickstart (Lumogis Web + Caddy + Core)

## Documentation structure

| Directory | Contents |
|-----------|----------|
| `architecture/` | Implementation architecture notes |
| `decisions/` | Architecture Decision Records (ADRs) |
| `development/` | Testing and CI for contributors: [`development/testing.md`](development/testing.md) |
| `deployment/` | First-run quickstart (published GHCR images): [`deployment/quickstart.md`](deployment/quickstart.md); upgrading; secure address at home and remote access: [`deployment/remote-access.md`](deployment/remote-access.md) |
| `extending/` | Guides for contributors and extension authors: [`extending/extractors.md`](extending/extractors.md), [`extending/code-extensions.md`](extending/code-extensions.md), [`extending/capability-contract-v1.md`](extending/capability-contract-v1.md) |
| `guides/` | Operational guides for self-hosters |
| `operators/` | Operator setup that needs an outside account: [`operators/oauth-email-setup.md`](operators/oauth-email-setup.md) |
| `security/` | Security audit summaries |
| `security-audit/` | Scanner baseline output (OWASP ZAP) |
| `testing/` | Test strategy |

## Architecture

- [`../ARCHITECTURE.md`](../ARCHITECTURE.md) — Core structure, Caddy routing, MCP/capability registry
- [`architecture/plugin-imports.md`](architecture/plugin-imports.md) — plugin import conventions
- [`architecture/tool-vocabulary.md`](architecture/tool-vocabulary.md) — LLM vs MCP tool naming

## Decisions / ADRs

- [`decisions/`](decisions/) — numbered ADRs, one per decision; the number and the file name identify the subject. Some numbers are missing: those records are not part of this repository
- MCP and the memory write surface start at **ADR 126**–**141**; the email features at **ADR 174**–**221**

## Operations

- [`deployment/quickstart.md`](deployment/quickstart.md) — first run from published **GHCR** images
- [`deployment/upgrading.md`](deployment/upgrading.md) — updating and going back
- [`deployment/remote-access.md`](deployment/remote-access.md) — secure address at home (HTTPS on your home network) and using Lumogis away from home
- [`guides/backup-restore.md`](guides/backup-restore.md) — backups and restore
- [`guides/troubleshooting.md`](guides/troubleshooting.md)
- [`guides/gpu-setup.md`](guides/gpu-setup.md)
- [`guides/connector-credentials.md`](guides/connector-credentials.md)
- [`guides/capability-egress-containment.md`](guides/capability-egress-containment.md) — containing community capability traffic
- [`guides/per-user-export-format.md`](guides/per-user-export-format.md)
- [`guides/structured-logging.md`](guides/structured-logging.md)
- [`guides/what-lumogis-knows.md`](guides/what-lumogis-knows.md) — member guide to the **What Lumogis knows** page
- [`guides/online-ai-cleaned.md`](guides/online-ai-cleaned.md) — asking an online AI with names and numbers hidden: what is hidden and what hiding can't do
- [`guides/home-assistant.md`](guides/home-assistant.md) — connect Home Assistant and Frigate so chat can answer about your home
- [`guides/reminders.md`](guides/reminders.md) — reminders from a page or a sentence in chat
- [`guides/do-it-for-me.md`](guides/do-it-for-me.md): a reminder, list items or a note prepared in chat from a document or note
- [`guides/deep-research.md`](guides/deep-research.md): a question researched on the web, answered with a report and its sources
- [`security/security-audit-2026-11.md`](security/security-audit-2026-11.md) and [`security/pre-launch-audit-2026.md`](security/pre-launch-audit-2026.md) — security audits

## Testing (reference)

- [`testing/automated-test-strategy.md`](testing/automated-test-strategy.md) — layered commands, CI gates, **`make debug`** / **`make test-list`**, and the **`orchestrator/tests/integration/`** membership rule (**ADR 194**)
- [`testing/paperless-live-fixture.md`](testing/paperless-live-fixture.md) — live paperless-ngx fixture lane; **`make compose-test-paperless`**
- [`../tests/integration/README.md`](../tests/integration/README.md) — live stack integration tests (repo-root HTTP lane)
- [`../scripts/debug/README.md`](../scripts/debug/README.md) — the test command inventory (**ADR 078**)

## Knowledge graph

- What the graph holds, what a connection means and how an AI should add to it (parts of it are sent to AI models): **[`LUMOGIS_SCHEMA.md`](LUMOGIS_SCHEMA.md)**
- Protocol and design narrative: **[`decisions/002-graph-store-falkordb.md`](decisions/002-graph-store-falkordb.md)**
- Compose / capability-service patterns (including optional HTTP KG bridges): **[`extending/extending-the-stack.md`](extending/extending-the-stack.md)**

## Lumogis Web and PWA

- [`../clients/lumogis-web/README.md`](../clients/lumogis-web/README.md) — SPA, codegen, production behind Caddy, Playwright and the **`make web-demo`** harness
- [`../clients/lumogis-mcp/README.md`](../clients/lumogis-mcp/README.md) — AGPL stdio bridge for Cursor (**ADR 135**); **`make lumogis-cursor-install`**
- [`../clients/lumogis-web/src/pwa/README.md`](../clients/lumogis-web/src/pwa/README.md) — service worker, Web Push, offline UX boundaries
- Optional Speaches STT Compose overlay: **`docker-compose.stt.yml`** and [the overlays in this repository](extending/extending-the-stack.md#overlays-in-this-repository)

## Lumogis Search (desktop overlay)

- [`../clients/lumogis-search/README.md`](../clients/lumogis-search/README.md) — AGPL Tauri 2 overlay for memory search against your household server (**ADR 080**–**083**: export, boundary, public CI, Persona A distribution; **ADR 090** system tray; **ADR 091** persona-aware Settings; **ADR 114** overlay GUI e2e harness; **ADR 144** Wayland re-summon via CLI `--toggle` + recovery hint)

## Extending and contributing

- [`extending/extending-the-stack.md`](extending/extending-the-stack.md) — compose overlays, capability services, adapters/plugins
- [`extending/capability-contract-v1.md`](extending/capability-contract-v1.md) — normative HTTP capability author guide (implements **ADR 169**)
- [`../CONTRIBUTING.md`](../CONTRIBUTING.md) — contributor setup and expectations; first-time contributors also get **`CONTRIBUTING-BEGINNERS.md`** (**ADR 084**)
- [`extending/examples/example_plugin/`](extending/examples/example_plugin/) — minimal plugin template
- [`../AGENTS.md`](../AGENTS.md) — coding-agent routing and guardrails
