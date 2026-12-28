# lumogis-graph

Standalone, out-of-process knowledge-graph capability service for Lumogis.

This is the first-party implementation of the [lumogis-graph service extraction ADR](../../docs/decisions/011-lumogis-graph-service-extraction.md) and related closeout docs. It runs
as a separate FastAPI process behind Core, owning FalkorDB writes and
exposing six `graph.*` tools via a mounted FastMCP server at `/mcp`.

The supported Compose merge is **`docker-compose.yml` + `docker-compose.falkordb.yml` + `docker-compose.graph.yml`** (the overlay adds the `lumogis-graph` service and env wiring for `GRAPH_MODE=service`).

## Quick reference

| Concern        | Where it lives in this tree |
| -------------- | --------------------------- |
| HTTP entrypoint     | `main.py`                                  |
| Wire contracts      | `models/webhook.py` (vendored from Core)   |
| Auth shim           | `auth.py` (single-user default; opt-in JWT)|
| Webhook intake      | `routes/webhook.py` → `webhook_queue.submit` |
| Member erasure      | `routes/erase_member.py`: `POST /erase-member`, called by Core with `GRAPH_WEBHOOK_SECRET` when an account is deleted |
| Synchronous context | `routes/context.py` (35 ms in-route budget) |
| Graph projection    | `graph/writer.py`                          |
| Graph queries       | `graph/query.py`                           |
| Reconciliation      | `graph/reconcile.py` (incl. orphan GC)     |
| Deleted and unshared items | `graph/evidence_cleanup.py`: removes `Document`, `Session`, `Note` and `AudioMemo` nodes whose row is gone, on the `on_evidence_removed` webhook and hourly |
| Quality jobs        | `quality/{deduplication,edge_quality,...}.py` |
| MCP server          | `kg_mcp/server.py` (named `kg_mcp/` to avoid shadowing the `mcp` PyPI package) |
| Tests               | `tests/` + `conftest.py` (pytest, in-container)         |

## HTTP authentication

KG endpoint auth is **not** the same as Core’s FastAPI `require_admin` matrix.
**Summary:** Public/health-style paths stay open by default; **`/webhook`** and **`/context`** require **`GRAPH_WEBHOOK_SECRET`** when not using the dev-only insecure flag; mutating **`/kg/*`** may require **`X-Graph-Admin-Token`** when **`GRAPH_ADMIN_TOKEN`** is set; **`/mcp`** needs a Core access JWT when **`AUTH_ENABLED=true`** (**`MCP_AUTH_TOKEN`** is refused then), the **`MCP_AUTH_TOKEN`** shared secret when auth is off and it is set, and is open as `"default"` when neither applies; MCP tools take no `user_id` (the caller comes from the bearer) and `graph.backfill` is admin-only (refused while **`GRAPH_ADMIN_TOKEN`** is set — use `POST /graph/backfill`). Every JWT is checked for `typ` and `tv`. With auth on, every `/kg/*` call and every non-GET `/graph/*` / `/codegraph/*` call needs an admin token (**`GRAPH_ADMIN_TOKEN`** stays an optional second check). The service is not routed by Caddy (compose network only), and the MCP SDK answers 421 to a non-loopback `Host`. See **`routes/`** (health, capabilities, webhook, context, kg, MCP) and **`auth.py`** for the exact matrix.

## Build & run

The service is built from the **repo root** because the Dockerfile pulls in
`services/lumogis-graph/` as part of the build context. Compose orchestrates
both pieces — merge **`docker-compose.yml`**, **`docker-compose.falkordb.yml`**, and **`docker-compose.graph.yml`** (see comments in those files).

```bash
# Standalone build (sanity check):
docker build -f services/lumogis-graph/Dockerfile -t lumogis-graph:dev .

# In a full Lumogis stack (the supported path):
docker compose -f docker-compose.yml -f docker-compose.falkordb.yml -f docker-compose.graph.yml up -d
```

## Tests

```bash
# In-container (the recommended path — matches CI):
make compose-test-kg

# Local venv (contributors only):
make test-kg
```

`make compose-test-kg` builds the `test` stage of the Dockerfile (which
extends the production runtime venv with pytest/pytest-asyncio/ruff and
copies `tests/` + `conftest.py` back in) and runs the full suite inside it.
The production image (default `docker build` target) excludes test
artefacts entirely — verified by the runtime stage's explicit
`rm -rf /app/tests /app/conftest.py /app/requirements-dev.txt` step.

Default test env (set by the Make target so unit tests never touch a real
backend):

| Var | Value | Why |
| --- | ----- | --- |
| `GRAPH_BACKEND`              | `falkordb` | satisfies `main.py:_hard_fail_if_no_falkordb` |
| `KG_ALLOW_INSECURE_WEBHOOKS` | `true`     | webhook auth tests turn this off explicitly |
| `KG_SCHEDULER_ENABLED`       | `false`    | keeps `register_scheduled_jobs` a no-op  |
| `LOG_LEVEL`                  | `ERROR`    | quieter test output                      |

## Vendored files

`models/{webhook,capability}.py` and `quality/{entity_constraints,edge_quality,deduplication}.py`
are generated from the canonical files under `orchestrator/` (the `quality/` copies
also get one fixed import rewrite, `services.*` → `quality.*`). Never edit them here.
After editing the Core copy run:

```bash
make sync-vendored
```

…and commit both files together. CI will fail if they drift.

## Environment

Configuration is shared with Core via the same env var names. See the
extraction plan §"Environment variables (full list)" for authoritative
docs. Service-specific knobs:

| Variable | Default | Purpose |
| -------- | ------- | ------- |
| `KG_SERVICE_PORT`           | `8001`  | uvicorn bind port |
| `KG_SCHEDULER_ENABLED`      | `true`  | turn off the daily reconcile / weekly quality jobs (e.g. dual-cluster setups) |
| `KG_ALLOW_INSECURE_WEBHOOKS`| `false` | dev-only opt-in to accept `/webhook` and `/context` without `GRAPH_WEBHOOK_SECRET` set |
| `GRAPH_WEBHOOK_SECRET`      | unset   | bearer token Core presents on `/webhook` and `/context` |
| `GRAPH_ADMIN_TOKEN`         | unset   | if set, `X-Graph-Admin-Token` on mutating `/kg/*`, `GET /graph/health` (this service), etc. — see **HTTP authentication** above and `routes/` |
| `MCP_AUTH_TOKEN`            | unset   | gates `/mcp` when `AUTH_ENABLED=false`; refused when `true` (a Core access JWT is required then) |
| `LUMOGIS_REQUIRE_TV_CLAIM`  | `true`  | access JWT without a `tv` claim → 401 (read from the shared `.env`, same rule as Core) |
| `LUMOGIS_CODEGRAPH_MAX_FILES` | `20000` | most source files one code-structure re-index may find; above it the run stops before writing (422). Zero or invalid = the default |
| `LUMOGIS_CODEGRAPH_MAX_NODES` | `200000` | same, for graph nodes |
| `LUMOGIS_CODEGRAPH_MAX_EDGES` | `400000` | same, for graph edges |
| `LUMOGIS_REQUIRE_SID_REVOCATION_CHECK` | `true` | access JWT whose sign-in has ended → 401 (read from the shared `.env`, same rule as Core) |

## License

AGPL-3.0-only. This service ships in the public `lumogis/lumogis`
repository (ADR 239). It is an optional component: Core runs without it, and the
extraction keeps the graph capability boundary clear in compose and manifests.
See `LICENSE` at repo root.
