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

---

## Optional backends

These are containers that specific adapters in the orchestrator connect to — the same relationship that Qdrant and Postgres have to the core. They are optional because each has a fallback: a simpler adapter that handles the common case without the extra container.

### FalkorDB — graph store for graph plugins

**File:** `docker-compose.falkordb.yml`  
**Why it is included:** The `GraphStore` port (`ports/graph_store.py`) defines the interface any graph backend must implement. FalkorDB is the reference backend — a lightweight, MIT-licensed property graph store that uses the Redis protocol. The orchestrator fires `Event.ENTITY_CREATED` and `Event.DOCUMENT_INGESTED` hooks; a graph plugin subscribes to these and writes nodes and edges. Graph plugins define their own schemas. Core itself never imports or connects to FalkorDB — it is entirely the plugin's concern.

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

**Per-user credentials (ADR 018).** When `AUTH_ENABLED=true`, the topic and optional bearer token are stored per user in the encrypted `user_connector_credentials` table under connector id `ntfy`. Each user (or an admin acting on their behalf) sets them via the connector-credentials API:

```http
PUT /api/v1/me/connector-credentials/ntfy
Content-Type: application/json

{"payload": {"topic": "alice-laptop", "token": ""}}
```

A missing row under `AUTH_ENABLED=true` logs `connector_not_configured` and that user's notification is skipped — `NTFY_TOPIC` / `NTFY_TOKEN` env vars are not consulted for delivery in that mode. The signal digest fans out per user: each user with signals in the window gets their own notification on their own topic.

**Single-user dev mode (`AUTH_ENABLED=false`).** Existing installs keep working unchanged: when no credential row exists, `NTFY_TOPIC` / `NTFY_TOKEN` env vars are used as a full fallback.

```bash
# AUTH_ENABLED=false fallback only:
NTFY_TOPIC=lumogis
# NTFY_TOKEN=   # set if you enable ntfy access control
```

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
docker compose up -d playwright
```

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
    model: claude-sonnet-4-20250514
    api_key_env: ANTHROPIC_API_KEY
    proxy_url: http://litellm:4000   # ← enable this
```

**Note on `api_key_env`:** Under `AUTH_ENABLED=true`, the literal env
var named here is **not** consulted at chat time — the API key is
resolved from each user's encrypted
`user_connector_credentials.llm_<vendor>` row instead (see
[`docs/LUMOGIS_REFERENCE_MANUAL.md`](../LUMOGIS_REFERENCE_MANUAL.md) §8 and integration tests for multi-user LLM paths). The `api_key_env` field stays
in `models.yaml` because it identifies which `llm_<vendor>` connector
the model maps to (mapping table:
`orchestrator/services/llm_connector_map.py`). Under
`AUTH_ENABLED=false` it falls back to the env var / `app_settings`
value as before.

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

Capability services often need to read from Core (memory, entities, context). Use the MCP server surface at `http://orchestrator:8000/mcp/` rather than the REST API — it is the supported public contract for external consumers and exposes read tools (such as `memory.search`, `memory.get_recent`, `entity.lookup`, `entity.search`, `context.build` and `recall`) and write tools (such as `add_memory` and `add_entity`). The registrations in `orchestrator/mcp_server.py` are the full list.

Configure your MCP client with:

- URL: `http://orchestrator:8000/mcp/` (note the trailing slash — the canonical, redirect-free path)
- Bearer token: create a per-user token (it starts `lmcp_`) in **Settings → Connected AI apps** and give it the `mcp:read` scope, plus `mcp:write` if the client must write. The older shared `MCP_AUTH_TOKEN` works only when sign-in is off

The MCP server is enabled automatically when the `mcp` Python package is installed (it is in `orchestrator/requirements.txt`). **Settings → Diagnostics** (turn on **Show developer tools** first) shows whether it is enabled.

### Discovering Core's manifest

Core publishes its own `CapabilityManifest` at `GET /capabilities`. It is behind normal sign-in like every other Core route: with sign-in on, send a bearer token. External tools — Thunderbolt, future capability marketplaces, your own installer — can discover the running Core's tools and version through the same contract that out-of-process services use.

### Shipped examples in this repository

- **Out-of-process graph capability (`GRAPH_MODE=service`)** — [`services/lumogis-graph/`](../../services/lumogis-graph/README.md) (AGPL-3.0-only, [ADR 229](../decisions/229-lum-855-kg-agpl-relicence.md)). Core treats the KG service like any capability service: manifests at `GET /capabilities`, webhook/context bridges, optional `CAPABILITY_SERVICE_URLS` discovery. Compose layout and env: `docker-compose.falkordb.yml` + `docker-compose.graph.yml` (see the overlay header). `service` is the only mode that works on the standard Core image; `inprocess` needs a Core build that includes the graph tree; **[`docs/decisions/002-graph-store-falkordb.md`](../decisions/002-graph-store-falkordb.md)** captures the architectural boundary.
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
