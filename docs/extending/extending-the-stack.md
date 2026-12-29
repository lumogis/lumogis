# Extending the stack

lumogis is built to be extended at every layer. This document covers two kinds of extension:

- **Stack add-ons** — optional Docker Compose overlays that activate additional capability
- **Code extensions** — adapters, plugins, signal sources, and action handlers written in Python

Both work independently. You can add a stack add-on without touching code, and you can ship a new adapter without changing any Docker configuration.

---

## How the overlay mechanism works

The stack is assembled from Compose files using the `COMPOSE_FILE` environment variable. Set `COMPOSE_FILE` in `.env` (or export it) to choose overlays — for example the GPU or FalkorDB files shipped in this repo. You can extend it by appending further overlays:

```bash
# In your .env
COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.litellm.yml
```

Each overlay is a standard Compose file that adds new containers or extends existing ones. Docker Compose merges them in order — later files extend or override what earlier files defined. This is how `docker-compose.gpu.yml` adds GPU resources to the Ollama container without touching the base file: it just redefines the `ollama` service with `deploy.resources` added.

After changing `COMPOSE_FILE`:

```bash
docker compose up -d
```

### Overlays in this repository

**Base `docker compose up -d`** (from **`docker-compose.yml`**) brings up **Orchestrator + Qdrant + Postgres + Ollama + Lumogis Web + Caddy + stack-control** (internal restart helper) **+ backup**—see service list in **`docker-compose.yml`**.

| Add-on | How | Notes |
|---|---|---|
| Knowledge graph (FalkorDB + `lumogis-graph` service) | **`docker-compose.falkordb.yml`** + **`docker-compose.graph.yml`** + `GRAPH_MODE=service` | **`GRAPH_MODE` defaults to `disabled`**. `service` is the only mode that works on the standard Core image; `inprocess` needs a Core build that includes `services/lumogis-graph/`. Setup: the overlay header and [`services/lumogis-graph/README.md`](../../services/lumogis-graph/README.md); steps: [quickstart § Turn on the knowledge graph](../deployment/quickstart.md#turn-on-the-knowledge-graph), and the state in **Settings → Knowledge graph** |
| LiteLLM | **`docker-compose.litellm.yml`** | Unified proxy overlay |
| Activepieces | **`docker-compose.activepieces.yml`** | Automation UI, on the Lumogis computer only (**[Activepieces](#activepieces--workflow-automation)**) |
| GPU | **`docker-compose.gpu.yml`** | NVIDIA Container Toolkit (**[`docs/guides/gpu-setup.md`](../guides/gpu-setup.md)**). **Optional** — Ollama runs on CPU without it. `make dev` includes this overlay only when Docker reports an `nvidia` runtime; force with **`LUMOGIS_GPU=1`** (hard-fails if absent) or **`LUMOGIS_GPU=0`** (never use it). |
| Speech-to-text sidecar | **`docker-compose.stt.yml`** | Speaches-backed **`POST /api/v1/voice/transcribe`**—see overlay comments and **`docs/guides/troubleshooting.md`**. The Release files carry it under the `stt` profile, switched on in `example.env` ([quickstart](../deployment/quickstart.md#speech-to-text)) |
| Web search (SearXNG) | **`docker-compose.searxng.yml`** | Release installs: **Settings → Web search**; overlay header for a checkout |
| Text cleaner | **`docker-compose.cleaner.yml`** | Release installs: **Settings → Text cleaner**; needs 14 GB of memory or more |
| Published images in a checkout | **`docker-compose.ghcr.yml`** | Pulls the Lumogis images from `ghcr.io` instead of building them |
| Playwright | **`docker-compose.playwright.yml`** | Browser for signal sources (**[Playwright](#playwright--javascript-rendered-scraping)**) |
| Egress containment | **`docker-compose.egress.yml`** | No direct internet for community capabilities; see the overlay header |
| Development | **`docker-compose.dev.yml`** | Source mounted with reload; used by `make dev` |
| LibreChat | `COMPOSE_PROFILES=librechat` (off in **`.env.example`**; retired in favour of Lumogis Web) | **[`docker-compose.yml`](../../docker-compose.yml)** profile comments |

Merge overlays with **`COMPOSE_FILE`** in `.env` (patterns in **`.env.example`**).

---

## Optional backends

These are containers that specific adapters in the orchestrator connect to — the same relationship that Qdrant and Postgres have to the core. They are optional because each has a fallback: a simpler adapter that handles the common case without the extra container.

### FalkorDB — graph store for graph plugins

**File:** `docker-compose.falkordb.yml`  
**Why it is included:** The `GraphStore` port (`ports/graph_store.py`) defines the interface any graph backend must implement. FalkorDB is the reference backend — a lightweight property graph store that uses the Redis protocol. It is source-available under the Server Side Public License v1, not open source. The orchestrator fires `Event.ENTITY_CREATED` and `Event.DOCUMENT_INGESTED` hooks; a graph plugin subscribes to these and writes nodes and edges. Graph plugins define their own schemas. Core itself never imports or connects to FalkorDB — it is entirely the plugin's concern.

Enable this overlay when you are building or running a graph plugin.

**Enable:**

```bash
# Add to COMPOSE_FILE in .env
COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.falkordb.yml

# Add to .env
FALKORDB_URL=redis://falkordb:6379
```

```bash
docker compose up -d falkordb
```

---

### ntfy — push notifications

**File:** `docker-compose.yml` (commented block)  
**Why it is included:** The orchestrator has a `Notifier` port (`ports/notifier.py`). The signal processor calls it for every high-relevance signal, and the daily digest calls it on schedule. By default, `config.get_notifier()` returns a `NullNotifier` that drops all notifications silently. Enabling ntfy wires up the real `NtfyNotifier` adapter (`adapters/ntfy_notifier.py`) — no code changes, just a config switch.

ntfy is the reference `Notifier` implementation for self-hosters: free, self-hosted, no external cloud dependency, and has a mobile app for receiving push notifications.

**Enable:** Uncomment the `ntfy` service and `ntfy_data` volume in `docker-compose.yml`, then add to `.env`:

```bash
NOTIFIER_BACKEND=ntfy
NTFY_URL=http://ntfy:80   # non-secret default; used when a credential row omits "url"
```

```bash
docker compose up -d ntfy
```

**Per-user credentials (ADR 018).** The topic and optional bearer token are stored per user in the encrypted `user_connector_credentials` table under connector id `ntfy`. Each user (or an admin acting on their behalf) sets them via the connector-credentials API:

```http
PUT /api/v1/me/connector-credentials/ntfy
Content-Type: application/json

{"payload": {"topic": "alice-laptop", "token": ""}}
```

A missing row logs `connector_not_configured` and that user's notification is skipped; the old `NTFY_TOPIC` / `NTFY_TOKEN` env vars are not used. The signal digest fans out per user: each user with signals in the window gets their own notification on their own topic.

**A public server sees your notifications.** With an address such as `https://ntfy.sh`, in `NTFY_URL` or in saved ntfy details (a member's own, the household's or the system's), notifications leave your home. They can include the sender, subject and a short summary of an email, and calendar entries. Whoever runs that server, or knows the topic's name, can read them. The `ntfy` service above keeps them on your own server. Through ntfy, reminders and the morning message only ever carry a fixed text.

ntfy web UI: [http://localhost:8088](http://localhost:8088). Subscribe on mobile via the ntfy app using your server address and the per-user topic.

---

### Playwright — JS-rendered page fetching

**File:** `docker-compose.playwright.yml`  
**Why it is included:** The signal pipeline has two page-fetching adapters: `page_scraper.py` (uses trafilatura — fast, no extra container, works for most sites) and `playwright_fetcher.py` (uses a Playwright browser — handles SPAs, JS-rendered content, and dynamically loaded feeds). Both implement the `SignalSource` protocol. When `PLAYWRIGHT_ENABLED=false`, the feed monitor routes `playwright` source types to the scraper as a fallback. When enabled, it routes them to the Playwright fetcher instead. No code changes required.

**Enable:**

```bash
# Add to COMPOSE_FILE in .env
COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.playwright.yml

# Add to .env
PLAYWRIGHT_ENABLED=true
PLAYWRIGHT_URL=http://playwright:3000
```

```bash
docker compose up -d
```

The browser runs on a network it shares with Core only, so run `up -d` without a service name: Core has to join that network too.

Set `source_type=playwright` on any signal source that requires full browser rendering.

---

## Proxy and observability

### LiteLLM — rate limiting and model observability

**File:** `docker-compose.litellm.yml`  
**Why it is included:** Both LLM adapters (`anthropic_llm.py` and `openai_llm.py`) already accept a `proxy_url` that overrides `base_url` transparently. LiteLLM is an OpenAI-compatible proxy that sits between the orchestrator and your LLM providers. The orchestrator has no idea it is there — it just sends requests to a different URL. Zero code changes. LiteLLM adds spend tracking, rate limiting, and a unified log across all providers.

**Enable:**

```bash
# Add to COMPOSE_FILE in .env
COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.litellm.yml
```

Uncomment `proxy_url` on whichever models you want to route through it in `config/models.yaml`:

```yaml
models:
  claude:
    adapter: anthropic
    model: claude-sonnet-5-6
    api_key_env: ANTHROPIC_API_KEY
    proxy_url: http://litellm:4000   # ← enable this
```

**Note on `api_key_env`:** The literal env
var named here is **not** consulted at chat time — the API key is
resolved from each user's encrypted
`user_connector_credentials.llm_<vendor>` row instead (see
[`docs/LUMOGIS_REFERENCE_MANUAL.md`](../LUMOGIS_REFERENCE_MANUAL.md) §8 and integration tests for multi-user LLM paths). The `api_key_env` field stays
in `models.yaml` because it identifies which `llm_<vendor>` connector
the model maps to (mapping table:
`orchestrator/services/llm_connector_map.py`).

```bash
docker compose up -d litellm
```

LiteLLM dashboard: [http://localhost:4000](http://localhost:4000), on the Lumogis host only.

**Security: keep LiteLLM off the network.** The overlay sets no master key, and
the models in `config/litellm.yaml` call Anthropic with the `ANTHROPIC_API_KEY`
from `.env`. Anyone who can reach port 4000 can therefore send requests on that
key without logging in, and every such request is billed to it.

- **What the overlay does.** It publishes port 4000 on `127.0.0.1` only. Core
  does not use the published port: it reaches the proxy as `http://litellm:4000`
  on the compose network.
- **What not to do.** Do not change the binding to `0.0.0.0` or a LAN address,
  and do not forward port 4000 on your router. On a host with the firewall off,
  that exposes the key to the whole local network.
- **Why there is no master key.** With `proxy_url` set, Core sends the provider
  key from `models.yaml` as the request key: the member's saved key, or the
  environment value when auth is off. LiteLLM with a master key would reject
  that key, so every proxied model call would fail. Supporting a master key
  needs a change in Core, not just an environment variable.
- **Other containers.** Any container on the Lumogis compose network can still
  reach `http://litellm:4000`. Only add overlays you trust alongside it.

To open the dashboard from another machine, use an SSH tunnel instead of
widening the binding:

```bash
ssh -L 4000:127.0.0.1:4000 you@lumogis-host
# then browse to http://localhost:4000 on your own machine
```

---

## External integrations

These are third-party tools that call the Lumogis API — they are consumers of the stack, not part of it. They extend what you can do *with* Lumogis rather than what Lumogis can do internally.

### Activepieces — workflow automation

**File:** `docker-compose.activepieces.yml`  
**Why it is included:** Lumogis exposes a full REST API (browse it at [http://localhost:8000/docs](http://localhost:8000/docs)). Activepieces is an open-source workflow automation tool — similar to n8n or Zapier — that lets you build automation flows against that API without writing code. Scheduled ingestion, signal-triggered actions, outbox processing, and cross-system workflows are all natural use cases. It is bundled as an overlay because the API is the natural integration surface and Activepieces is a self-hosted option that fits the privacy model.

Activepieces does not call any internal orchestrator code and has no Python adapter. It communicates entirely via HTTP.

**Enable:**

```bash
# Generate secrets and add to .env
echo "AP_ENCRYPTION_KEY=$(openssl rand -hex 16)" >> .env
echo "AP_JWT_SECRET=$(openssl rand -hex 32)" >> .env

# Add to COMPOSE_FILE in .env
COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.activepieces.yml
```

```bash
docker compose up -d activepieces
```

Activepieces UI: [http://localhost:8080](http://localhost:8080)

**It answers on the Lumogis computer only.** The overlay publishes port 8080 on `127.0.0.1`, because Activepieces holds the database login (the same one Lumogis uses), runs its flows unsandboxed, and on a fresh install lets whoever opens it first make an account. Don't widen the binding. To use it from another computer, open an SSH tunnel there and then go to [http://localhost:8080](http://localhost:8080) on that computer:

```bash
ssh -L 8080:127.0.0.1:8080 you@your-lumogis-computer
```

Webhooks that other devices send to Activepieces stop working, because they can no longer reach it.

**If you ran it before this change**, run `docker compose up -d` once after the update (a restart keeps the old port). Then look once through Activepieces for accounts and flows you don't know.

If you find one, assume somebody else has read the database:

1. Run `docker compose stop activepieces` and take `docker-compose.activepieces.yml` out of `COMPOSE_FILE` in `.env`, so it stays stopped.
2. Change the database password. Editing `POSTGRES_PASSWORD` alone does nothing to an existing database. Run `docker compose exec postgres psql -U lumogis -d lumogis -c '\password'` (use your own `POSTGRES_USER` and `POSTGRES_DB` if you changed them) and type the new password twice. Then set `POSTGRES_PASSWORD` in `.env` to the same value and run `docker compose up -d`.
3. Change every password and key you saved in Activepieces, at the service it belongs to.

Other containers on the Lumogis network can still reach Activepieces, so only add overlays you trust. Use Docker 28 or newer: older versions let devices on the same network segment reach a port published on `127.0.0.1`.

On first startup Postgres creates a separate `activepieces` database automatically.

---

## Adding your own overlay

Any container that should be on the same network as the orchestrator can be added as an overlay:

```yaml
# docker-compose.myservice.yml
services:
  myservice:
    image: myimage:latest
    ports:
      - "9000:9000"
    environment:
      SOME_VAR: ${SOME_VAR}
```

Add it to `COMPOSE_FILE` and run `docker compose up -d myservice`. Your container can reach the orchestrator, Qdrant, Postgres, and Ollama by their service names.

---

## Out-of-process capability services

> **Start here:** [**Capability Contract v1 — author guide**](capability-contract-v1.md)
> is the normative reference for building an HTTP capability (manifest fields, the
> invoke request/response envelope, auth, versioning, and a "fork this" checklist).
> The section below is a short overview; the guide is the source of truth.

Capability services are separate containers — your own or third-party — that expose tools over HTTP and are discovered by Core at startup. They are the right extension point when:

- Your code cannot live inside the Core process (different runtime, heavy dependencies, GPU isolation, separate licence)
- You want to ship a service with its own release cadence
- You need to run on a separate host or scale independently

In-process plugins (`plugins/<name>/`) are first-party only: Core refuses to load any other plugin directory, because in-process code has all of Core's privileges. Third-party extensions are capability services.

### The contract

Every capability service exposes three endpoints (full detail in the
[author guide](capability-contract-v1.md)):

- `GET /capabilities` — returns a `CapabilityManifest` JSON (schema in `orchestrator/models/capability.py`)
- `GET /health` — returns 200 when ready
- `POST {invoke.path}` — invoke one tool. Core POSTs the **v1 request envelope**
  `{"contract_version","tool","arguments","meta"}` and expects the **response
  envelope** `{"ok":true,"output":…}` (or `{"ok":false,"error":…}` at HTTP 200 on
  failure). Default path `/tools/{tool_name}`.

The manifest declares the service's identity, version, transport, tools (with JSON schemas), auth, contract version, and the minimum Core version it requires. A minimal example:

```json
{
  "name": "lumogis-memory-pro",
  "id": "lumogis.memory.pro",
  "version": "0.1.0",
  "type": "service",
  "transport": "http",
  "license_mode": "commercial",
  "maturity": "preview",
  "description": "Long-window memory tier with cross-session summarisation.",
  "contract_version": "1.0",
  "auth": { "mode": "bearer", "credential_ref": "reserved" },
  "tools": [
    {
      "name": "memory.long_search",
      "description": "Search across all archived sessions.",
      "license_mode": "commercial",
      "is_write": false,
      "invoke": { "method": "POST", "path": "/tools/memory.long_search" },
      "input_schema": { "type": "object", "properties": { "query": { "type": "string" } }, "required": ["query"] },
      "output_schema": { "type": "object", "properties": { "results": { "type": "array" } }, "required": ["results"] }
    }
  ],
  "health_endpoint": "/health",
  "capabilities_endpoint": "/capabilities",
  "permissions_required": [],
  "config_schema": { "type": "object", "properties": {} },
  "min_core_version": "0.3.0rc1",
  "maintainer": "you@example.com"
}
```

### Registering with Core

Add the service's base URL to `.env`:

```bash
# One service
CAPABILITY_SERVICE_URLS=http://my-service:8001

# Multiple services — comma-separated, no spaces around commas required
CAPABILITY_SERVICE_URLS=http://lumogis-memory-pro:8001,http://lumogis-graph-pro:8002
```

Restart the orchestrator. Core will:

1. Fetch each service's `/capabilities` manifest at startup
2. Refuse to register the service if its `min_core_version` is greater than Core's `__version__`
3. Probe `/health` immediately, then every 60 seconds
4. Re-fetch every manifest every 5 minutes (so version bumps on the service container surface without a Core restart)

A registered service appears in `GET /` under `capability_services`, and is counted in **Settings → Diagnostics** (turn on **Show developer tools** first). Failures to reach a service are logged as warnings — Core boots cleanly even when every declared service is unreachable.

### Add the service to your stack

Capability services are just containers on the same Docker network as the orchestrator, so the standard overlay pattern from earlier in this guide applies:

```yaml
# docker-compose.my-capability.yml
services:
  my-capability:
    image: my-capability:latest
    environment:
      LUMOGIS_CORE_URL: http://orchestrator:8000
    # No port mapping needed — Core reaches it by service name on the
    # internal network. Add a port mapping only if you want to call it
    # directly from the host for debugging.
```

```bash
# .env
COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.my-capability.yml
CAPABILITY_SERVICE_URLS=http://my-capability:8000
```

```bash
docker compose up -d my-capability
```

### Calling Core back from a capability service

Core has an MCP server surface at `/mcp/`, with read tools (such as `memory.search`, `memory.get_recent`, `entity.lookup`, `entity.search`, `context.build` and `recall`) and write tools (such as `add_memory` and `add_entity`). The registrations in `orchestrator/mcp_server.py` are the full list.

It is switched off by default. Until `LUMOGIS_MCP_ENABLED=true` is set in `.env` (then `docker compose up -d`), every request to it answers 404.

It answers only to this computer's own names (`localhost`, `127.0.0.1` and `[::1]`), so it is for programs on the same computer. A capability service in another container cannot use it: a request to `http://orchestrator:8000/mcp/` is refused.

Configure your MCP client with:

- URL: `http://localhost:8000/mcp/` (note the trailing slash, the canonical, redirect-free path)
- Bearer token: create a per-user token (it starts `lmcp_`) in **Settings → Connected AI apps** and give it the `mcp:read` scope, plus `mcp:write` if the client must write. The older shared `MCP_AUTH_TOKEN` no longer works

**Settings → Diagnostics** (turn on **Show developer tools** first) shows whether AI apps can connect.

### Discovering Core's manifest

Core publishes its own `CapabilityManifest` at `GET /capabilities`. It is behind normal sign-in like every other Core route: send a bearer token. External tools — Thunderbolt, future capability marketplaces, your own installer — can discover the running Core's tools and version through the same contract that out-of-process services use.

### Shipped examples in this repository

- **Out-of-process graph capability (`GRAPH_MODE=service`)** — [`services/lumogis-graph/`](../../services/lumogis-graph/README.md) (AGPL-3.0-only, [ADR 239](../decisions/239-lum-855-kg-publication-as-built.md)). Core treats the KG service like any capability service: manifests at `GET /capabilities`, webhook/context bridges, optional `CAPABILITY_SERVICE_URLS` discovery. Compose layout and env: `docker-compose.falkordb.yml` + `docker-compose.graph.yml` (see the overlay header). `service` is the only mode that works on the standard Core image; `inprocess` needs a Core build that includes the graph tree; **[`docs/decisions/002-graph-store-falkordb.md`](../decisions/002-graph-store-falkordb.md)** captures the architectural boundary.
- **`lumogis-mock-capability`** — Tiny **non-production** second service for contract / discovery smoke tests. Overlay: `tests/compose/docker-compose.mock-capability.yml`. See [`services/lumogis-mock-capability/README.md`](../../services/lumogis-mock-capability/README.md).

---

## Code extensions

Stack add-ons add containers. Code extensions add capability to the orchestrator itself, and are changes to Core that arrive as pull requests. To extend Lumogis without changing Core, use a [capability service](capability-contract-v1.md).

| What you want to add | Where | How it is picked up |
|---|---|---|
| New file type extractor | `adapters/` | `@extractor(".ext")` on a function returning `str`, `list[DocElement]` or `ExtractResult`; discovered by `get_extractors()`. See [extractors](extractors.md) |
| New storage or model backend | `adapters/` | Implement the Protocol in `ports/` and add a branch to its factory in `config.py` |
| New chat tool | Core or a first-party plugin | A `ToolSpec` registered with the `TOOL_REGISTERED` hook |
| New signal source | several places | No recipe yet; open a Discussion first |
| New action handler | `actions/handlers/` | `register_action(ActionSpec(...))`, with the module imported at start-up in `main.py` |
| New in-process plugin | `plugins/<name>/` | First-party only: the name must be in `FIRST_PARTY_PLUGINS` |

Each of these is described in [Extending Core with code](code-extensions.md).
