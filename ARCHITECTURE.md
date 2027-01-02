# Lumogis Architecture

This document explains how the lumogis orchestrator (**Core**) is structured and how the pieces fit together. Read this before contributing code. For a **single consolidated overview** aimed at operators and contributors (components, mental model, Web surfaces, deployment, roadmap disambiguation), see [`docs/LUMOGIS_REFERENCE_MANUAL.md`](docs/LUMOGIS_REFERENCE_MANUAL.md). For decisions on *why* specific technologies were chosen, see `docs/decisions/`. For the **post-remediation** framing (Core as policy kernel, tool catalog overlay, household-control `/api/v1` facades), see [ADR 028 — Self-hosted extension architecture and household control surfaces](docs/decisions/028-self-hosted-extension-architecture-and-household-control-surfaces.md).

**Stores and optional services (high level):** **Postgres** (metadata, audit, users), **Qdrant** (vectors / hybrid search), **Ollama** (local embed + LLM). **FalkorDB** backs the knowledge graph when the graph feature is enabled (in-process plugin and/or **`GRAPH_MODE=service`** with the **`lumogis-graph`** HTTP service — see `docker-compose.falkordb.yml` and `docker-compose.graph.yml`). **Testing:** layered pytest, integration, and web targets are summarized in [`docs/testing/automated-test-strategy.md`](docs/testing/automated-test-strategy.md).

---

## Finding your way around the code

The boxes in the [architecture picture](#data-flow) are containers. The code
lives in these directories:

| If you want to work on... | Look in |
|---------------------------|---------|
| Ask/Do permissions, action registry, executor, audit | `orchestrator/actions/` |
| Source monitors — feed, calendar, page change, system | `orchestrator/signals/` |
| Ingest, search, memory, entities, tools, MCP | `orchestrator/services/` |
| Plugin hooks and in-process extensions | `orchestrator/plugins/` |
| Config singletons and protocol interfaces | `orchestrator/ports/` + `orchestrator/adapters/` |
| LLM provider clients (Ollama, LiteLLM, cloud) | `orchestrator/providers/` |
| API routes | `orchestrator/routes/` (household API in `routes/api_v1/`) |
| Domain models and DTOs | `orchestrator/models/` |
| External connector wiring | `orchestrator/connectors/` |
| Admin and operator dashboard | `orchestrator/dashboard/` (`index.html`) |
| Unauthenticated `/web/` login shell (static HTML) | `orchestrator/dashboard/web_index.html` |
| Web SPA (frontend) | `clients/lumogis-web/` |
| Graph service (GRAPH_MODE=service) | `services/lumogis-graph/` |
| Text cleaner service (optional) | `services/lumogis-cleaner/` |
| Docker compose files | `docker/` + repo root `docker-compose.*.yml` (install overlays) + `tests/compose/` (test and CI stacks) |
| Database migrations and schemas | `postgres/` |
| Stack control scripts | `stack-control/` |

> `orchestrator/providers/` holds LLM provider client code — not the web
> frontend. The web SPA lives at `clients/lumogis-web/`.

---

## Five concepts

Everything in the codebase maps to exactly one of five concepts:

| Concept | Lives in | Purpose |
|---|---|---|
| **Services** | `orchestrator/services/` | Business logic — ingest, search, memory, entity extraction, routines |
| **Adapters** | `orchestrator/adapters/` | One file per external system. Swap a backend by writing one adapter. |
| **Plugins** | `orchestrator/plugins/` | Optional, self-contained first-party extensions. Core works without any. |
| **Signals** | `orchestrator/signals/` | Source monitors that detect and score incoming events |
| **Actions** | `orchestrator/actions/` | Executable operations with audit logging and Ask/Do enforcement |

---

## Data flow

![Lumogis architecture: the browser talks only to Caddy, which passes it on to Lumogis Web and Core. On your machine, Core works with Ollama, the stores, stack-control and, if added, the speech engine and the lumogis-graph service; backup copies the data. An online AI is outside, used only if you add one.](branding/lumogis_architecture.svg)

† **Graph capability** is optional. The bundled community stack defaults **`GRAPH_MODE=disabled`**. Falkor-backed in-process projection, HTTP graph capability services, and related Compose overlays ship in this repository under AGPL-3.0-only (**[ADR 239](docs/decisions/239-lum-855-kg-publication-as-built.md)**). **`GRAPH_MODE=service`** is the only mode that works on the standard Core image; `inprocess` needs a Core build that includes `services/lumogis-graph/`. Architectural contract: **`ports/graph_store.py`** (Protocol) plus **[`docs/decisions/002-graph-store-falkordb.md`](docs/decisions/002-graph-store-falkordb.md)** and **`docs/extending/extending-the-stack.md`**.

Ingest, indexing, and retrieval run on your machine. Local inference keeps the whole loop on your host; a cloud model is **opt-in**. It answers when the member picks it, or when Auto finds a chat too long for the model at home, or finds no model at home, and the privacy level allows it. It gets the question, the chat so far, the member's personal instructions, the facts Lumogis keeps about the member and facts other members shared with the household, the passages Core picked, any attached files or pictures, and what the model looks up in your files, memory and connected home while it answers. A chat never sends the whole library or the search index. An admin can also give it background work, such as feed summaries or finding how the people and places in what you add are connected; it then gets the text for that work.

```mermaid
flowchart LR
    Docs["Your documents<br/>PDF · DOCX · text · notebooks · images"]
    Ask["Household question"]
    Ans["Grounded answer<br/>with citations"]

    subgraph Host["Your machine — default, nothing leaves"]
        Index["Qdrant vectors + Postgres<br/>+ optional knowledge graph"]
        Retrieve["Hybrid retrieval<br/>dense + keyword"]
        Local["Local LLM · Ollama"]
        Index --> Retrieve
    end

    Docs -->|ingest · chunk · embed| Index
    Ask --> Retrieve
    Retrieve -->|question · chat so far · instructions<br/>picked passages · attachments · lookups| LLM{"LLM"}
    LLM -->|default| Local
    LLM -.->|opt-in: the same,<br/>never the library or index| Cloud["Cloud model<br/>you enable"]
    Local --> Ans
    Cloud -.-> Ans
```

---

## Lumogis Web and Caddy

The default `docker-compose.yml` runs **Caddy** (host **80** / **443**), **`lumogis-web`** (nginx serving the Vite SPA from `clients/lumogis-web/`), and the **orchestrator** on **8000**. Browsers should use the **same origin** as Caddy (e.g. `http://localhost/`) so refresh cookies and `csrf.require_same_origin` line up.

**Routing (Caddy → upstream):** `/api/*`, `/events`, `/v1/*`, `/mcp/*`, `/health`, and root-mounted **legacy** orchestrator routes from `routes/admin.py` (e.g. `/dashboard`, `/settings`, `/graph/*`, `/kg/*`, `/review-queue`, `/backup`, `/restore`, `/permissions`, `/browse`, `/export`, `/entities/*`) go to `orchestrator:8000` **before** the catch-all to `lumogis-web:80`. The SPA’s nginx `try_files` would otherwise return `index.html` for those paths and hide the FastAPI pages.

**Operators:** set `LUMOGIS_PUBLIC_ORIGIN` to the browser’s canonical URL when Lumogis has one fixed address; compose trusts only the Caddy container for `X-Forwarded-For` (`LUMOGIS_TRUSTED_PROXIES=caddy`); upstream proxies in front of Caddy go in `LUMOGIS_CADDY_TRUSTED_PROXIES`. See `.env.example`.

**Direct ports**, on the Lumogis computer only (published on `127.0.0.1`): Core at `http://localhost:8000` (Swagger at `/docs`) and, when `COMPOSE_PROFILES` contains `librechat`, LibreChat at `http://localhost:3080`. LibreChat is not behind Caddy; it talks to `http://orchestrator:8000/v1` ([`config/librechat.coldstart.yaml`](config/librechat.coldstart.yaml)).

---

## Dependency direction

```
routes → services → ports ← adapters
                  ↕
               config
                  ↑
               plugins (via hooks only)
               signals (fire hooks on receipt)
               actions (registered with register_action, executed by executor)
```

Arrows point in the direction of imports. The rule: **nothing imports inward past its layer boundary**.

- Routes import services (never adapters or ports directly)
- Services import ports (never concrete adapters)
- Adapters implement ports
- Plugins, signals, and actions import from `ports/`, `models/`, `events.py`, and `hooks.py` — never from `services/` or `adapters/`
- **Plugins (precise list):** see [`docs/architecture/plugin-imports.md`](docs/architecture/plugin-imports.md) — in-tree first-party code may have a **documented** `config` import; everything else should stay on the default allow-list
- `config.py` is the only place that instantiates concrete adapters

---

## Ports and the config factory

`ports/` contains Protocol interfaces — Python structural typing contracts. Every swappable backend has a corresponding port. The signatures are documented in each module.

| Port | Methods |
|---|---|
| `VectorStore` | `ping`, `create_collection`, `ensure_payload_index`, `ensure_tenant_payload_index`, `upsert`, `search`, `delete`, `delete_where`, `set_payload`, `count`, `count_where` |
| `MetadataStore` | `ping`, `execute`, `fetch_one`, `fetch_all`, `isolated_transaction`, `transaction` |
| `Embedder` | `ping`, `vector_size`, `embed`, `embed_batch` |
| `Reranker` | `rerank` |
| `LLMProvider` | `chat`, `chat_stream` |
| `GraphStore` | `ping`, `create_node`, `create_edge`, `query` |
| `SignalSource` | `poll`, `ping` |
| `ActionHandler` | `execute`, `can_reverse` |
| `Notifier` | `notify` |
| `NotificationChannel` | `channel_id`, `deliver` |
| `SpeechToText` | `ping`, `transcribe` |
| `TextToSpeech` | `ping`, `speak` |
| `WebSearchProvider` | `search`, `healthy` |
| `TextCleaner` | `find`, `health` |
| `SpeechModelInstaller` | `model_installed`, `install_model` |
| `InjectionScanner` | `scan` |
| `SecretsScanner` | `scan` |
| `ToolResultScanner` | `scan` |

`config.py` reads environment variables, constructs the appropriate concrete adapter, and returns it. Subsequent calls return the same cached instance (singleton pattern):

```python
from config import get_vector_store

vs = get_vector_store()   # QdrantStore, or any future alternative
vs.upsert(...)
```

Swapping a backend: write a new adapter satisfying the Protocol, add a factory branch in `config.py`, set the env var. Zero service-layer changes.

### Singleton caching

`config.py` keeps constructed adapters in a module-level `_instances` dict. The `get_*()` factories follow this pattern:

```python
_instances: dict[str, object] = {}


def get_vector_store() -> VectorStore:
    if "vector_store" not in _instances:
        backend = os.environ.get("VECTOR_STORE_BACKEND", "qdrant")
        if backend == "qdrant":
            from adapters.qdrant_store import QdrantStore

            _instances["vector_store"] = QdrantStore(
                url=os.environ.get("QDRANT_URL", "http://qdrant:6333")
            )
        else:
            raise ValueError(f"Unknown vector store backend: {backend}")
    return _instances["vector_store"]
```

### Startup health checks

During the FastAPI lifespan, `main.py` pings the two hard requirements, the vector store and the metadata store, and raises `RuntimeError` (Core does not start) if either is unreachable. Optional services degrade instead: when speech-to-text is enabled and does not answer, Core logs a warning and starts.

### VectorStore hybrid search

`VectorStore.search()` accepts an optional `sparse_query: str | None = None` parameter. The `QdrantStore` adapter uses it to perform BM25 + dense hybrid search on the `documents` collection with Reciprocal Rank Fusion (RRF). Community adapters must include the parameter in their `search()` signature; they may safely ignore it if their backend does not support sparse vectors.

---

## Extractor auto-discovery

File type extractors in `adapters/` are discovered by `config.get_extractors()`, which imports every module under `adapters/` and collects functions decorated with **`@extractor(".ext")`** (`extractor()` in `orchestrator/config.py`). No factory branches, no port, no Protocol, and no manual registry entries in `config.py`. An extractor returns `str`, `list[DocElement]` or `ExtractResult`.

```python
# adapters/epub_extractor.py
from config import extractor


@extractor(".epub")
def extract_epub(path: str) -> str:
    ...
```

The simplest reference is `adapters/text_extractor.py`. See [How to write a new extractor](docs/extending/extractors.md).

This is deliberately minimal. Extractors are pure functions with no dependencies on the rest of the system.

---

## Event constants and hook dispatch

`events.py` defines all hook event names as string constants on the `Event` class. Never use raw strings for hook events — always use `Event.*`:

```python
class Event:
    DOCUMENT_INGESTED      = "on_document_ingested"
    ENTITY_CREATED         = "on_entity_created"
    SESSION_ENDED          = "on_session_ended"
    TOOL_REGISTERED        = "on_tool_registered"
    CONTEXT_BUILDING       = "on_context_building"
    SIGNAL_RECEIVED        = "on_signal_received"
    FEEDBACK_RECEIVED      = "on_feedback_received"
    ACTION_EXECUTED        = "on_action_executed"
    ACTION_REGISTERED      = "on_action_registered"
    ROUTINE_ELEVATION_READY = "on_routine_elevation_ready"
    # ... see events.py for the full list
```

`hooks.py` provides two dispatch modes — the choice matters:

| Function | Behaviour | When to use |
|---|---|---|
| `hooks.fire(event, *args)` | Calls all listeners **synchronously** in the request thread | Lightweight, in-request work where the caller needs completion before continuing |
| `hooks.fire_background(event, *args)` | Submits all listeners to a **ThreadPoolExecutor** | Slow or non-critical work (graph updates, signal handling) |

Using `fire_background` for slow work (like graph construction) prevents the ingest endpoint from blocking on plugin processing. Using `fire` for tool registration ensures tools are available before the first request is served.

---

## Route file structure

Routes live in two places:

- `routes/` — the older, root-mounted routes: chat (`routes/chat.py`), data such as `GET /search` and `POST /ingest` (`routes/data.py`), signals, actions and audit, the SSE stream (`routes/events.py`) and the admin routes (`routes/admin.py`).
- `routes/api_v1/` — the household API that Lumogis Web uses, mounted under `/api/v1`.

The committed OpenAPI snapshot (`clients/lumogis-web/openapi.snapshot.json`) lists the API paths.

`main.py` creates the FastAPI app, installs the middleware (including authentication), defines the lifespan (start-up checks, collection setup, plugin loading, scheduled jobs, shutdown), includes the routers and mounts `/mcp`.

---

## Typed models

`models/` contains Pydantic models for API and service contracts:

- **Pydantic models** at route boundaries and stable service contracts (request/response shapes, serialisation)
- **Plain dataclasses or dicts** for lightweight internal data passing within a single service
- **`ToolSpec`** (frozen dataclass) — mandatory metadata for every tool registered via hooks, used by `run_tool()` for structural permission enforcement
- **Read-only tool catalog** — `orchestrator/services/unified_tools.py::build_tool_catalog` assembles a deterministic snapshot of LLM, MCP, capability, and action-registry tool surfaces (not wired into the chat loop). Terminology: [`docs/architecture/tool-vocabulary.md`](docs/architecture/tool-vocabulary.md).

New routes must define Pydantic request and response models. Services pass plain dicts internally.

---

## Signal infrastructure

`signals/` contains the monitors that poll for new events:

| Module | What it does |
|---|---|
| `feed_monitor.py` | Schedules one job for every stored source and dispatches it by kind: RSS and page sources, Paperless and email, and the other kinds `_build_adapter` knows |
| `page_monitor.py` | Web page change detection (hash-based) |
| `calendar_monitor.py` | The older single-user CalDAV polling; no longer runs, because sign-in is always on |
| `system_monitor.py` | Health conditions such as disk usage, backup age and queue depth |

The signal processing pipeline:

1. A `SignalSource` adapter's `poll()` returns a list of `Signal` objects
2. `services/signal_processor.py` scores each signal and stores it via `MetadataStore`
3. `hooks.fire_background(Event.SIGNAL_RECEIVED, signal=signal)` notifies listeners

Source rows come from the `sources` table, and the source kinds are hard-coded in `signals/feed_monitor.py`. A new kind needs changes in several places: see [Extending Core with code](docs/extending/code-extensions.md#signal-sources).

---

## Actions foundation

`actions/` implements the Ask/Do safety model:

| Component | Purpose |
|---|---|
| `registry.py` | Stores registered action definitions |
| `executor.py` | Enforces Ask/Do mode, calls handlers, records results |
| `audit.py` | Immutable append-only audit log (stored in Postgres) |
| `reversibility.py` | Metadata about whether an action can be undone |
| `handlers/` | One file per action domain (for example IMAP write-back and SMTP send) |

**Ask/Do enforcement** is set per member and per connector, and starts in Ask:
- **Ask** → a write runs only when the person approved that action (for example from **Approvals**); otherwise the executor refuses it and records the refusal.
- **Do** → the executor runs the handler and records the result.
- **Routine elevation:** after 15 approvals of the same action with no edits, Core fires `ROUTINE_ELEVATION_READY` to propose it. Nothing is ever switched to Do automatically.

Every action execution (success, failure, approval, rejection) is logged to `audit_log` in Postgres. The log is append-only — no updates, no deletes.

---

## Ecosystem plumbing — out-of-process capability services and the MCP surface

In addition to in-process plugins, Core can discover and interact with **out-of-process capability services** (separate containers that expose tools over HTTP) and has its own **MCP server**, switched off by default, so external clients can use Lumogis as infrastructure when an operator turns it on.

```
                                ┌──────────────────────────┐
                                │   Out-of-process         │
                                │   capability services    │
                                │   (declared via env var) │
                                └────────────┬─────────────┘
              GET /capabilities              │  HTTP
              GET /health                    ▼
        ┌──────────────────────┐    ┌────────────────┐
        │ CapabilityRegistry   │◄───┤ httpx async    │
        │  (services/          │    │ client +       │
        │   capability_        │    │ APScheduler    │
        │   registry.py)       │    │ (5 min refresh,│
        │                      │    │  60 s health)  │
        └──────────┬───────────┘    └────────────────┘
                   │
        Surfaced on │
                   ▼
        ┌──────────────────────────────────────────────┐
        │ GET /            mcp_enabled, mcp_auth_      │
        │                  required, capability_       │
        │                  services{...}               │
        │ GET /health      capability_services summary │
        │ GET /capabilities  Core's own manifest       │
        │ /mcp/            FastMCP streamable HTTP     │
        │                  (stateless, JSON)           │
        └──────────────────────────────────────────────┘
```

Four pieces, all additive — Core boots cleanly when no capability services are configured and when the MCP SDK is absent.

### Capability manifest (`models/capability.py`)

A `CapabilityManifest` is the contract that any out-of-process service publishes at `GET /capabilities`. It declares the service's `id`, `version`, `transport` (`http` or `mcp`), `license_mode` (`community` or `commercial`), `maturity` (`preview` / `stable` / `deprecated`), the list of `tools` it exposes (with hand-coded JSON input/output schemas), required permissions, a config schema, the minimum Core version it needs, and a maintainer string. Core's own manifest is built by `mcp_server.build_core_manifest()` and served at `GET /capabilities`.

### CapabilityRegistry (`services/capability_registry.py`)

Discovers services declared in the `CAPABILITY_SERVICE_URLS` env var (comma-separated base URLs). For each URL it fetches `/capabilities`, validates the manifest, compares `min_core_version` against `__version__.py` using `packaging.version.Version`, then probes `/health`. Discovery and health checking are both async (`httpx.AsyncClient`) and parallel; `discover_sync()` and `check_all_health_sync()` wrap them with `asyncio.run()` so APScheduler — which is synchronous — can call them on its threadpool. A `transport=` constructor parameter is reserved for tests (`httpx.MockTransport`).

The registry is a singleton on `config.get_capability_registry()` and is owned by the FastAPI lifespan. Sequence at startup is strict: discover → immediate one-shot health probe → register the two interval jobs (5-minute discovery refresh, 60-second health refresh).

### Health surface

| Endpoint | What changed | Why |
|---|---|---|
| `GET /` | Adds `capability_services{<id>: {healthy, version, tools, last_seen_healthy}}` plus `mcp_enabled` (AI apps can connect) and `mcp_auth_required` | The dashboard already polls this for live status; it is the natural home for detailed per-service info |
| `GET /health` | Adds a minimal `capability_services{registered, healthy}` summary | Symmetry — keeps the JSON shape predictable for external monitors without making them parse the full registry |

Capability service failures are **never** escalated to Core's overall health status. A service being down is informational; the 200/503 contract on `/health` continues to track Postgres only.

### MCP server surface (`mcp_server.py` + `routes/capabilities.py`)

The connection is off unless `LUMOGIS_MCP_ENABLED=true` (`config.is_mcp_enabled()`, unknown values are off). While it is off, `auth_middleware` answers every `/mcp` request with 404 before any origin or token check, the session manager is not started, no key for an AI app can be made, and Core's manifest and tool list leave the tools out. `mcp_server.is_serving()` is the one question to ask whether AI apps can connect. See [the decision](docs/decisions/421-lum-1192-connected-ai-apps-off.md).

While it is on, Core exposes memory and knowledge tools over MCP at `/mcp/`, registered one by one in `build_fastmcp()`:

- **Read tools**, such as `memory.search`, `memory.get_recent`, `entity.lookup`, `entity.search`, `context.build` and `recall`.
- **Write tools**, such as `add_memory`, `add_entity`, `add_relation`, `forget`, `update_observation` and `checkpoint`. A token that carries scopes needs `mcp:write` for them (tokens made in Lumogis Web carry scopes). A sign-in token, a token without scopes, the old shared token and an open `/mcp/` are not limited by scope.

`mcp_server.py` is the full list. The tools are wrappers over the services; business logic stays in `services/`.

Transport: `FastMCP(stateless_http=True, json_response=True)` mounted at `/mcp` via `app.mount`. Stateless mode is a deliberate scope choice — each call is self-contained, so there are no sessions, no streaming and no server→client notifications. The canonical client URL is **`/mcp/`** with the trailing slash; `POST /mcp` triggers a 307 redirect that some HTTP clients drop the `Authorization` header on.

Lifespan integration: the SDK's `StreamableHTTPSessionManager` requires its anyio task group to be active even in stateless mode, so the FastAPI lifespan calls `mcp.session_manager.run().__aenter__()` after building a fresh `FastMCP` via `build_fastmcp()`. The factory is rebuilt per lifespan startup because `session_manager.run()` is single-shot per `FastMCP` instance.

### Auth

`auth_middleware` in `auth.py` gates `/mcp/*`. While the connection is off it answers 404. While it is on, first an Origin guard refuses browser requests from anywhere but the local machine. Then the bearer token is checked:

- A per-user `lmcp_…` token (created in **Settings → Connected AI apps**) works.
- A valid sign-in token (JWT) also works. A request with no token, or with the old shared `MCP_AUTH_TOKEN`, is rejected.

`GET /capabilities` is behind normal sign-in like every other Core route: it needs a bearer token.

### What is NOT in scope here

- **Plugin loading** is unchanged. Capability services are out-of-process containers; plugins are in-process Python packages under `plugins/`. They serve different extension points.
- **`plugins/graph/`** is untouched.
- The MCP surface on Core intentionally stays a small set of memory and knowledge tools. Heavier or specialised tools (e.g. graph query surfaces, multi-source packs) belong in **separate capability services** that Core discovers via `CAPABILITY_SERVICE_URLS`, not in `mcp_server.py`.

See [ADR-010 — Ecosystem plumbing](docs/decisions/010-ecosystem-plumbing.md) for the rationale and known technical debt.

---

## Plugin system

Plugins live in `plugins/<name>/` with an `__init__.py`. They are **first-party only**: at start-up the loader imports a plugin only when its name is in `FIRST_PARTY_PLUGINS` (`plugins/__init__.py`) and refuses any other directory, because in-process code has all of Core's privileges. Extensions from outside this repository are [capability services](docs/extending/capability-contract-v1.md).

Plugin interaction points:

```python
from actions.registry import register_action
from events import Event
from fastapi import APIRouter
from hooks import fire
from hooks import register
from models.actions import ActionSpec
from models.tool_spec import ToolSpec


# Listen for events (callbacks receive keyword arguments)
def on_ingested(**kwargs) -> None: ...


register(Event.DOCUMENT_INGESTED, on_ingested)

# Register a chat tool (my_handler is called with the input and user_id)
fire(
    Event.TOOL_REGISTERED,
    ToolSpec(
        name="my_tool",
        connector="my-plugin",
        action_type="my_tool",
        is_write=False,
        definition={"name": "my_tool", "description": "...", "parameters": {"type": "object"}},
        handler=my_handler,
    ),
)

# Register an action
register_action(
    ActionSpec(
        name="my_action",
        connector="my-plugin",
        action_type="my_action",
        is_write=True,
        is_reversible=False,
        handler=my_action_handler,
    )
)

# Expose an API route
router = APIRouter(prefix="/my-plugin")


@router.get("/status")
def status(): ...
```

**Default for plugin packages:** import only from `ports/`, `models/`, `events.py`, and `hooks.py`. Do not import from `services/` or `adapters/`.

**`config`:** In-tree, first-party plugins (e.g. the shipped `plugins/graph` package) may import `config` for documented graph-mode and factory access only. That is a narrow exception, not a general second wiring layer — see [`docs/architecture/plugin-imports.md`](docs/architecture/plugin-imports.md) for the full rule.

Plugins are additive, never required. See [ADR-005](docs/decisions/005-plugin-boundary.md).

---

## Running tests and linting

```bash
make test               # unit tests — no Docker needed (mock adapters in conftest.py)
make lint               # ruff check + ruff format --check
make test-integration   # full-stack integration tests — requires docker compose up -d
```

Unit tests use mock adapters from `tests/conftest.py`. No running Docker services are needed for the unit suite. Integration tests in `tests/integration/` run against the live stack via `httpx`. For the full matrix (compose-test, web, KG, Playwright), see [`docs/testing/automated-test-strategy.md`](docs/testing/automated-test-strategy.md).
