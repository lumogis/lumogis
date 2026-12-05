# Lumogis agent orientation

Concise onboarding for AI assistants and contributors working in the **`lumogis/lumogis`** public tree. Summarises **committed evidence** in the checkout — not a live external backlog.

**Maintainer note:** This file is authored under **`docs/public-export/`** in the private product repo and substituted into the AGPL export by **`scripts/create-upstream-export-tree.sh`**. It is **not** the private maintainer context pack.

---

## Last refreshed

| Field | Value |
| --- | --- |
| **Date** | **2026-12-05** |
| **Branch / commit** | **`main`** @ **`1df9f190`** (refreshed for the public **0.16.0** snapshot) |
| **Evidence consulted** | `README.md`, `ARCHITECTURE.md`, `CONTRIBUTING.md` (offline test environment), `CONTRIBUTING-BEGINNERS.md` (export template), `Makefile`, `docs/capabilities.md`, `docs/deployment/quickstart.md` (Sign-in: the first visitor creates the admin; Speech-to-text), `docs/deployment/upgrading.md` (Turn on speech-to-text after an update), `docs/deployment/remote-access.md` (Secure address at home), `TELEMETRY.md` (every outbound contact), `CHANGELOG.md` **[0.16.0]** + **[0.15.0]**, `docs/decisions/263–312`, `NOTICE`, `clients/lumogis-web/src/features/settings/settingsNav.ts`, `.github/workflows/web-e2e.yml`, `docs/help.md`, `docs/LUMOGIS_REFERENCE_MANUAL.md` §Email + §Actions, `docs/guides/capability-egress-containment.md`, `docs/guides/connector-credentials.md`, `docs/testing/automated-test-strategy.md`, `docs/testing/README.md`, `docs/decisions/192–260`, `tests/integration/test_egress_containment.py`, `.github/workflows/ci.yml`, `scripts/public-export-strip-list.txt`, `scripts/test-env.sh`, `CHANGELOG.md` **[0.13.0]** + **[0.12.0]**, `docs/deployment/upgrading.md`, `docs/decisions/262-lum-980-install-from-published-images.md`, `.github/workflows/release-assets.yml`, `scripts/debug/README.md` |

---

## What Lumogis is

- **Self-hosted household knowledge base** — data and indexes stay on hardware you control (Docker Compose, **AGPL-3.0-only**; copyright Proptagon Pty Ltd, see `NOTICE`).
- **Core** = FastAPI orchestrator; **Lumogis Web** = first-party SPA behind **Caddy** (same-origin) — search, document-chat, capture, sharing, **email triage** (`/email`), unified document library, and **Settings** (five groups: You · AI models · Privacy and data · Apps · Household).
- **Lumogis Search** = Tauri 2 desktop overlay for memory search against your household server (`clients/lumogis-search/`).
- **Household sharing** — per-user personal/shared scopes; documents and entities can be published to the household with scoped visibility.
- **Knowledge graph** — optional FalkorDB-backed graph service (`services/lumogis-graph/`), **AGPL-3.0-only** and part of this tree; off by default (`GRAPH_MODE=disabled`).
- **Optional LibreChat** profile exists for OpenAI-compatible chat; Lumogis Web is the primary surface.
- **Not** a Lumogis-operated SaaS — operators run their own stack.

Published container images (`ghcr.io/lumogis/lumogis-orchestrator`, `-web`, `-stack-control`, `-backup`, `-caddy`, `-graph`) are built and attested from **this public repo** — see **ADR 037** (`docs/decisions/037-ghcr-publish-public-repo-only.md`). Households install from two files attached to each GitHub Release (`docker-compose.yml`, `example.env`) and nothing is built — **ADR 262**; a checkout's `docker-compose.yml` builds the images instead. The release files carry optional components as Compose profiles: `stt` (speech-to-text, on in `example.env`) and `graph` (off until an admin turns it on).

---

## Repository map

| Path | Role |
| --- | --- |
| `CONTRIBUTING-BEGINNERS.md` | First-time contributor steps + copy-paste agent prompt |
| `orchestrator/` | Core — APIs, services, plugins, actions, signals |
| `clients/lumogis-web/` | Lumogis Web SPA |
| `clients/lumogis-search/` | Lumogis Search desktop overlay (Tauri 2) |
| `services/lumogis-graph/` | Knowledge-graph service (FalkorDB; runs beside Core in `GRAPH_MODE=service`) |
| `stack-control/` | Compose/stack helper service |
| `postgres/` | DB init and migrations |
| `docker/`, `docker-compose*.yml` | Runtime and optional profiles |
| `docs/decisions/` | ADRs |
| `docs/architecture/` | Architecture notes |
| `docs/capabilities.md` | Feature catalogue |
| `docs/LUMOGIS_REFERENCE_MANUAL.md` | Operator narrative |
| `docs/testing/` | Test strategy + **TEST-COVERAGE-MATRIX-*** (core/web) |
| `scripts/` | Doctor, debug runners, fixtures |
| `docker/test-runner/`, `docker/test-env/`, `scripts/test-env.sh` | Offline test-runner image and throwaway test databases (Docker only) |
| `.github/workflows/` | CI — `ci.yml` (lint and unit tests against live Postgres, Qdrant, FalkorDB and Greenmail service containers on Docker-assigned ports, compose-policy, egress containment and guard, web Docker build, **web-checks** lane, `openapi-check`, doctor and backup integration, security audit); `web-e2e.yml` (Playwright against a fresh stack that claims itself: the core journeys on a push, the full suite on pull requests, nightly via `web-e2e-nightly.yml` and by hand — **ADR 284**, **ADR 305**), `web-e2e-ollama.yml` (label-gated real-model specs); release: `publish-image.yml`, `release-assets.yml`, `release-smoke.yml` (**ADR 278**), attestation workflows; plus `search-overlay-build.yml`, `changelog.yml` |

---

## Architecture anchors

- **Five concepts:** Services, Adapters, Plugins, Signals, Actions — see [`ARCHITECTURE.md`](../ARCHITECTURE.md).
- **Ask / Do** for tool and action safety — **ADR 006**.
- **Household scopes** — personal/shared/system memory and document visibility — **ADR 015**, **ADR 155**; every point in the `conversations` collection is built by one helper, `services.memory.conversation_payload()`, so shared notes and audio memos recall like sessions — **ADR 255**.
- **Capture** — Quick Capture inbox (edit, commit to memory) and read-only archive for indexed captures — **ADR 161**.
- **Tool catalog** read-only observation vs execution — `orchestrator/services/unified_tools.py`, **ADR 034**.
- **MCP** = external interoperability layer — `orchestrator/mcp_server.py`, memory read/write tools — **ADR 017**, **ADR 128–135**.
- **Context building** — hybrid entity selection and budgets — **ADR 051**; optional chat auto-RAG — **ADR 059**, **ADR 106**.
- **Conversation history** — chats are saved on the server as you go and summarised after a quiet period — **ADR 281** (earlier: **ADR 074**, **ADR 085**, **ADR 156**).
- **Chat in Lumogis Web** — renderer, replacing a question and timeouts (**ADR 287**); files and photos attached in a chat (**ADR 291**); personal instructions (**ADR 296**); how an answer was made: thinking, steps, answering model, long-chat warning (**ADR 297**); message tree, fork, export, pin and temporary chat (**ADR 298**); suggested follow-up questions (**ADR 303**); looked-up documents by default and named under the answer (**ADR 280**), handed to the model above the chat history (**ADR 282**, **ADR 302**), and without a reranker only when close enough in meaning (**ADR 300**); Ollama context size and broken tool calls (**ADR 283**); default local model stays `llama3.2:3b` (**ADR 286**).
- **Lumogis Web look and help** — one design system (**ADR 279**), one look and one vocabulary with a vocabulary test (**ADR 299**), help pages that match the app (**ADR 289**), a first run a household can finish while Core downloads the models (**ADR 292**), installing on a phone (**ADR 295**) and phone polish (**ADR 301**); one desktop sidebar that holds the chat list, the chat list's two sections and one sheet style on a phone (**ADR 310**).
- **Settings structure** — five groups (You · AI models · Privacy and data · Apps · Household); one **AI models** page with the household default model (`GET /api/v1/models` `default_model_id`, `PUT /api/v1/admin/models/default`) and a Fits / Tight / Too big badge per local model; optional parts listed only once set up (`GET /api/v1/me/shell` flags, `requires` / `addLabel` in `settingsNav.ts`); an admin **Apps** page (`GET /api/v1/admin/apps`, counts only); old addresses redirect — **ADR 309**.
- **Licence** — `LICENSE` is the unmodified AGPLv3 text; `NOTICE` carries the copyright holder (Proptagon Pty Ltd), "version 3 only" and `SPDX-License-Identifier: AGPL-3.0-only`; source headers read `Copyright (C) 2026 Proptagon Pty Ltd`; contributions need CLA version 2.0 (`CONTRIBUTING.md`) — **ADR 312**.
- **Settings (admin sections)** — system status, search/retrieval settings (BGE reranker toggle), read-only feature-flags panel, **safety playground** (dry-run injection probes) — **ADR 074**, **ADR 159**, **ADR 160**, **ADR 168**.
- **Capability security** — invoke contract v1, permission scopes on connector grants, community (untrusted) sandbox for out-of-process capabilities, optional container egress containment overlay — **ADR 169**, **ADR 170**, **ADR 171**, **ADR 172**, **ADR 173**; operator guide: `docs/guides/capability-egress-containment.md`.
- **Email connector (IMAP + SMTP)** — read-only mailbox polling and on-box classification (**ADR 174**); per-user taxonomy and optional label write-back (**ADR 175**, **ADR 176**, **ADR 183**); poll cursor safety (**ADR 177**); optional IMAP egress containment (**ADR 178**) and process-wide outbound ceiling (**ADR 179**); proactive surfacing (**ADR 180**); household SMTP send with Ask/Do (**ADR 185**); reply threading and send UX (**ADR 186**, **ADR 187**); voice dictation in composer fields (**ADR 188**); OAuth mailbox connect (**ADR 190**); sender unsubscribe (**ADR 191**); attachment review at **`/email/attachments`** with per-mailbox filing toggles and paperless overlap consent (**ADR 192**, **ADR 193**); mailbox poll health stamped at IMAP connect with a four-code taxonomy (**ADR 195**); OAuth refresh failures carry the same taxonomy (**ADR 196**); SMTP send opt-in maps connection failures to distinct HTTP codes (**ADR 197**); post-setup send enablement on the mailbox card (**ADR 198**); mailbox hosts are read from the stored source URL without decrypting the credential (**ADR 199**), and a credential whose host or port drifts from that URL is rejected (**ADR 200**); recoverable failed sends listed on Approvals with Save to Drafts (**ADR 202**). Lumogis Web **`/email`** triage, unified **`/documents`**, and recoverable-send recovery — see `docs/capabilities.md` and `docs/LUMOGIS_REFERENCE_MANUAL.md` §Email.
- **Email, later decisions** — email is a core opt-in integration (**ADR 205**); reading a message extracts its text and never renders sender HTML (**ADR 207**, **ADR 208**); local search over stored message text (**ADR 211**); unified read across mailboxes and an on-demand sending address (**ADR 213**, **ADR 214**); mailbox auth method in source health (**ADR 225**); transient OAuth refresh failures back off and honour `Retry-After` (**ADR 228**); IMAP hosts in IDNA A-label form (**ADR 237**); the IMAP egress allow file applies itself on change (**ADR 304**).
- **Action proposals** — approved proposals execute via atomic claim with terminal failure on the first attempt (no background drain) — **ADR 201** (amends **ADR 040**).
- **Sources and connectors** — `PATCH /sources/{id}` edits any source and every poller records health (**ADR 215**); RSS/page outbound policy (**ADR 216**); each member creates their own sources (**ADR 217**); connector test-connection and on/off switch (**ADR 218**, **ADR 219**); pause/resume a source (**ADR 226**); a switched-off connector is not advertised as active (**ADR 238**); the "what may Lumogis do" autonomy page (**ADR 220**); which connectors Approvals may switch to DO — write-action connectors and known capability services, never read-only tool connectors or one with a hard-limited action (**ADR 258**).
- **Knowledge graph** — AGPL-3.0-only and published here (**ADR 229**, as built **ADR 239**), optional and included, not a "premium" tier, and called "Knowledge graph" on every page (**ADR 311**); **`GRAPH_MODE=service` is the only mode that works on the standard Core image** (`inprocess` needs a Core build that includes `services/lumogis-graph/`); fail-closed service mode (**ADR 035**); entity merges repoint typed edges to the winner (**ADR 234**); every node the writer projects carries `scope`, which the visibility filter behind `/graph/stats`, ego, path and mentions requires (**ADR 260**); orphan GC covers personal nodes and co-occurrence counts are idempotent (**ADR 259**); graph pages load cytoscape and Alpine from same-origin vendored files with SRI (**ADR 256**).
- **Per-user ownership** — chat `read_file` and the filename fallback follow search visibility, `POST /ingest` is an admin-only rescan of the configured library folders, `GET /browse` is admin-only (**ADR 230**).
- **Platform** — one process only: boot refuses `WEB_CONCURRENCY` / `--workers` > 1; Postgres connection pool (**ADR 210**); phased forgot-password (**ADR 209**); privacy-mode hint where cloud models are blocked (**ADR 227**); transient chat status outside the answer text (**ADR 224**); background LLM jobs pick their model from one task table (**ADR 241**); chat session summaries stay on local models (**ADR 250**); Lumogis-owned files live in the workspace and are in the backup snapshot (**ADR 248**).
- **Install and update** — two release files, `docker compose up -d`, then `docker compose pull && docker compose up -d` to update; the release compose is generated by `scripts/release/build_release_compose.py`, the orchestrator image creates the schema on a new database, and Settings → Diagnostics warns when the compose file is older than the images (**ADR 262**, `docs/deployment/upgrading.md`); every release is installed and checked on clean amd64 and arm64 machines before it is published (**ADR 278**); going back resets the database only after the restore's checks pass (**ADR 306**).
- **Entries and the knowledge graph** — correct what Lumogis knows: list, mentions and rename (**ADR 266**), change an entry's kind (**ADR 269**), merge two entries with undo (**ADR 270**), delete an entry so it is not learned again (**ADR 272**); an edit's refresh never re-shares an entry just unshared (**ADR 308**); the admin Knowledge graph page (**ADR 267**) and one-click graph for Release installs (**ADR 271**); entity routes work in every graph mode (**ADR 263**); graph dedup keeps the personal-scope filter (**ADR 264**); the graph service binds `/mcp` to the caller and checks token version (**ADR 265**); `make rollback` restores the previous images (**ADR 268**); `make backup` runs inside the running backup container and `make rollback` keeps the overlays set in `.env` (**ADR 274**).
- **Speech-to-text** — on by default in the release install: the Speaches sidecar runs under the `stt` Compose profile, Core installs the speech model itself (at start-up, a background retry, and on demand), dictation failures reach Lumogis Web as typed codes (`stt_disabled`, `stt_model_missing`, `stt_unreachable`), and the model comes from `huggingface.co`; checkouts keep it opt-in via `docker-compose.stt.yml`; an update does not switch it on for an existing install (**ADR 277**, amends **ADR 031**; `docs/deployment/quickstart.md` § Speech-to-text).
- **Secure address at home** — opt-in **Settings → Home address** registers an `https://….homes.lumogis.app` name for the home network with a Let's Encrypt certificate; Core carries a public registration value as a code default, detects the computer's address before Turn on, and re-applies the Caddy site in place when a setting changes (**ADR 275**); a switch of certificate authority restarts Caddy when it keeps serving the other one (**ADR 276**); see `docs/deployment/remote-access.md` § Secure address at home.
- **Default install and deployment** — sign-in is on by default: the first person to open Lumogis Web creates the admin account, secrets are generated into `.env` on first start, and Lumogis Web has no single-user mode (**ADR 273**, superseding parts of **ADR 247**); the orchestrator API is published on `127.0.0.1` only, Caddy is the only trusted proxy, and the orchestrator runs as the checkout owner (**ADR 246**); Caddy closes idle Core connections first (**ADR 245**); `make doctor` checks Caddy's trusted proxy against the compose gateway (**ADR 253**); the LiteLLM overlay is loopback-only (**ADR 240**); Core refuses to start on a lost data folder and keeps a cross-store integrity report (**ADR 285**); what an `.env` value and an indexed-folder path may contain (**ADR 307**).
- **Sessions and credentials** — account-state changes end every credential, access and refresh tokens are kept apart (**ADR 243**); refresh rotation re-checks the session inside its transaction (**ADR 252**); per-member Web client state is wiped at sign-out and member switch (**ADR 242**); sign out everywhere ends Web Push and live streams on every device (**ADR 293**); security audits publish a summary of fixed findings only (**ADR 249**).
- **Test layout** — repo-root `tests/integration/` = HTTP smoke against a running Core (its `api` fixture signs in when the stack has sign-in on); `orchestrator/tests/integration/` = in-process against real backends with membership enforced by a pytest marker hook — **ADR 194**; CI runs those against live service containers, and an unreachable backend fails instead of skipping — **ADR 257**; a failed CI or release check names the check and its reason — **ADR 294**; see `docs/testing/automated-test-strategy.md`.
- **Injection defences** — ingest sanitisation, optional secrets scanning on user config, optional tool-result scanning — see `docs/capabilities.md`.
- **Lumogis Search export** — public AGPL overlay at `clients/lumogis-search/`; installer CI ships in this tree — **ADR 080**, **ADR 082**; open-core boundary — **ADR 081**, and **ADR 229** for the knowledge graph.

For operator deployment: [`docs/deployment/quickstart.md`](deployment/quickstart.md), [`README.md`](../README.md).

---

## Verification commands (contributors)

| Layer | Typical command |
| --- | --- |
| Orchestrator unit | `make test` |
| Offline test environment (Docker only) | `scripts/test-env.sh run --tier 1 -- make test`; tier 2 adds throwaway Postgres, Qdrant and FalkorDB — see `CONTRIBUTING.md` |
| Integration hermeticity (touching `orchestrator/tests/integration/`) | `make check-integration-hermeticity` |
| Lint | `make lint` |
| Compose integration | `make compose-test`, `make compose-test-integration` |
| Compose policy (CI parity) | `make compose-policy-check` — run when changing `docker-compose*.yml`, capability overlays, or egress fixtures |
| Capability egress containment (Docker) | `make egress-containment-test` — asserts allowed hosts reach upstream **un-intercepted** and denied hosts are refused; run when changing the proxy overlay or its allow-list |
| Web | `make web-test`, `make web-lint`, `make web-build`, `make web-e2e-prove` (`LUMOGIS_E2E_SUITE=journey` for the core journeys, `full` by default); CI runs lint, unit tests, build and the PWA dist check on every push (**ADR 235**); global CSS classes must be `lumogis-`-prefixed (**ADR 222**) |
| Knowledge graph service | `make compose-test-kg` (Docker; graph service suite, not part of `make test`); `make test-graph-parity` (slow; own compose project, service-mode Rescan) |
| Live ingest lane | `make e2e-ingest-live` (Docker, 15–40 min; seeded stack with sign-in on and `GRAPH_MODE=service`; fails on any skip) |
| Search overlay (Vitest + Rust) | `cd clients/lumogis-search && npm test`; `make search-dev`, `make search-build` |
| OpenAPI CI contract | `make openapi-check` |
| Release install files | `make release-compose`; `orchestrator/tests/test_release_compose.py` — run when changing `docker-compose.yml` |
| Coverage matrix format | `make coverage-matrix-check` (core/web matrices) |
| ADR numbering (PRs adding an ADR) | `make adr-check` — fails on a new duplicate number in `docs/decisions/` |
| Script exec bits | `make exec-bit-check` — committed shell scripts must be `100755` (**ADR 236**) |
| Fast local debug chain | `make debug`, `make test-list` — see `scripts/debug/README.md` |
| Operator health | `make doctor` |
| No analytics libraries in Core | `make verify-no-telemetry` |

Full strategy: [`docs/testing/automated-test-strategy.md`](testing/automated-test-strategy.md). Feature→test map: [`docs/testing/README.md`](testing/README.md).

---

## How to work as an agent here

1. **First-time contributors:** start with **`CONTRIBUTING-BEGINNERS.md`** (human steps + fenced paste prompt).
2. Read **`AGENTS.md`** (guardrails) and this file (orientation).
3. Read **`ARCHITECTURE.md`** before structural code changes.
4. Prefer **small, scoped** diffs; match existing style in touched modules.
5. Run tests that match touched paths; paste summaries in PRs.
6. For security-sensitive behaviour, read **`SECURITY.md`** and relevant ADRs before proposing changes.
7. Use **GitHub Issues** for follow-ups.

---

## Related docs (depth)

- [`docs/README.md`](README.md) — documentation index
- [`docs/extending/extending-the-stack.md`](extending/extending-the-stack.md) — plugins and extension
- [`CHANGELOG.md`](../CHANGELOG.md) — shipped product changes (latest tagged: **0.16.0**; **0.14.0** added the release smoke; **0.13.0** was the first release installed from two release files; **0.12.0** brought the knowledge graph into this tree)
- [`TELEMETRY.md`](../TELEMETRY.md) — no analytics, and every outbound contact Lumogis makes (image downloads, Ollama's first-start model pulls, the speech model, the admin update check, the opt-in secure address, connectors you set up); keep it current when a change adds one
