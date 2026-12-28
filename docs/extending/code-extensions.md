# Extending Core with code

This page covers the extension points that need a change to Core and therefore a pull request here. For a new file type, see [extractors](extractors.md). To add something **without** changing Core, run it as a [capability service](capability-contract-v1.md): that is the extension point for third parties.

Before you propose a new port, change a Protocol signature or add a dependency, open a Discussion so the approach can be agreed first.

## Extension points

### Storage and model backends

Each backend implements a Protocol from `orchestrator/ports/`; the factory in `orchestrator/config.py` picks one from the environment. Services only ever see the Protocol. The ports and their methods are listed in [ARCHITECTURE.md](../../ARCHITECTURE.md#ports-and-the-config-factory).

A vector store implements all of these (`ports/vector_store.py` documents each one):

| Method | Purpose |
|---|---|
| `ping` | Reachability check; does not raise |
| `create_collection` | Create a collection if it is missing |
| `ensure_payload_index` | Index a payload field (a no-op if unsupported) |
| `ensure_tenant_payload_index` | Index a tenant field (a no-op if unsupported) |
| `upsert` | Insert or replace one vector and its payload |
| `search` | Nearest neighbours above a score threshold |
| `delete` | Delete one vector by id |
| `delete_where` | Delete every point matching a payload filter |
| `set_payload` | Change payload fields on every point matching a payload filter |
| `count` | Number of points in a collection |
| `count_where` | Number of points matching a payload filter |

Start from this skeleton and fill in every method. `adapters/qdrant_store.py` is the reference implementation. Visibility and privacy depend on the filter methods, so none of them may be left out or ignore its filter.

```python
# orchestrator/adapters/my_store.py

from ports.vector_store import VectorStore


class MyStore(VectorStore):
    def ping(self) -> bool: ...

    def create_collection(self, name: str, vector_size: int) -> None: ...

    def ensure_payload_index(self, collection: str, field: str) -> None: ...

    def ensure_tenant_payload_index(self, collection: str, field: str) -> None: ...

    def upsert(self, collection: str, id: str, vector: list[float], payload: dict) -> None: ...

    def search(
        self,
        collection: str,
        vector: list[float],
        limit: int,
        threshold: float,
        filter: dict | None = None,
        sparse_query: str | None = None,
    ) -> list[dict]: ...

    def delete(self, collection: str, id: str) -> None: ...

    def delete_where(self, collection: str, filter: dict) -> None: ...

    def set_payload(self, collection: str, payload: dict, filter: dict) -> None: ...

    def count(self, collection: str) -> int: ...

    def count_where(self, collection: str, filter: dict) -> int: ...
```

Then add your branch to the factory and document the variable in `.env.example`:

```python
# orchestrator/config.py

def get_vector_store() -> VectorStore:
    if "vector_store" not in _instances:
        backend = os.environ.get("VECTOR_STORE_BACKEND", "qdrant")
        if backend == "qdrant":
            from adapters.qdrant_store import QdrantStore

            _instances["vector_store"] = QdrantStore(
                url=os.environ.get("QDRANT_URL", "http://qdrant:6333")
            )
        elif backend == "mystore":  # your branch
            from adapters.my_store import MyStore

            _instances["vector_store"] = MyStore()
        else:
            raise ValueError(f"Unknown vector store backend: {backend}")
    return _instances["vector_store"]
```

### Chat tools

A chat tool is a function the chat model can call while it answers. It is declared with a `ToolSpec` (`models/tool_spec.py`):

| Field | Meaning |
|---|---|
| `name` | Unique tool name |
| `connector` | The connector whose Ask/Do mode applies |
| `action_type` | What is recorded and checked for this call |
| `is_write` | `True` if the tool changes anything |
| `definition` | The function definition the model sees: `name`, `description`, `parameters` (JSON Schema) |
| `handler` | The function that runs |
| `available` | Optional: a function returning whether the tool can be used now. It is checked when the model's tool list is built and again when the tool is called, so a tool that needs something set up (a connected service) is offered only while it is |
| `unavailable_reason` | Optional: the fixed words shown for a tool that is not available |
| `egress` | Optional, default `False`. `True` if the tool sends data outside the household (a page fetch, an external API); declare it honestly |
| `arg_policy` | Optional. Per argument name, `"sensitive"` (the whole value counts) or `"closed_set"` (the handler checks it against a list the household controls) |
| `result_is_core_text` | Optional, default `False`. Only for a tool whose result is built entirely from Lumogis's own words and validated ids; never for a result that carries document or device text. Core tools only |
| `runs_as` | Optional, default none. A fixed account the tool always acts as, whoever asked: its Ask/Do setting and its log entry. Core tools only |

A tool that writes or sets `egress` is not run in an answer that holds text from documents, the web or earlier answers, or when Lumogis has no record of what the member wrote; the model is told the action needs approval. A read that sets neither is unaffected.

The handler is called as `handler(input_, user_id=...)` and returns a string. `user_id` is keyword-only and required: use it to keep one member's data away from another's. When `is_write` is `True` the call goes through the connector's Ask/Do check, and it is blocked in Ask mode. Only a connector with a registered action, or a capability service, can be switched to Do, so a write tool on any other connector stays blocked.

Register the spec with the `TOOL_REGISTERED` hook, as `plugins/graph/__init__.py` does:

```python
from events import Event
from hooks import fire
from models.tool_spec import ToolSpec


def _count_words(input_: dict, *, user_id: str) -> str:
    return str(len(input_.get("text", "").split()))


fire(
    Event.TOOL_REGISTERED,
    ToolSpec(
        name="count_words",
        connector="word-tools",
        action_type="count_words",
        is_write=False,
        definition={
            "name": "count_words",
            "description": "Count the words in a piece of text.",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "The text."}},
                "required": ["text"],
            },
        },
        handler=_count_words,
    ),
)
```

This runs inside the Core process, so it is open to Core and first-party plugins only. A chat tool is **not** an MCP tool: MCP tools are registered one by one in `build_fastmcp()` in `mcp_server.py`, which is a change to Core. Third parties offer tools through a [capability service](capability-contract-v1.md).

### Signal sources

There is no recipe for a new kind of signal source yet, because an adapter alone is never polled. A new kind also needs a branch in `_build_adapter` (`signals/feed_monitor.py`), a way to create the source (`routes/signals.py`), a decision about the per-user source cap (`_CAPPED_SOURCE_TYPES` in the same file) and a form in Lumogis Web. Open a Discussion before you start. To pull outside content without changing Core, use a capability service, or one of the existing kinds (an RSS feed or a web page).

### Action handlers

An action is something Lumogis can do in the outside world. Declare it with an `ActionSpec` (`models/actions.py`) and register it with `register_action`. The executor checks the connector's Ask/Do mode before it calls the handler, and records the result.

```python
# orchestrator/actions/handlers/note_action.py

from actions.registry import register_action
from models.actions import ActionResult
from models.actions import ActionSpec


def _write_note(input: dict, *, user_id: str) -> ActionResult:
    return ActionResult(success=True, output="noted")


register_action(
    ActionSpec(
        name="write_note",
        connector="notes",
        action_type="write_note",
        is_write=True,
        is_reversible=False,
        handler=_write_note,
    )
)
```

Handler modules are not discovered automatically. Import yours at start-up in `orchestrator/main.py`, next to the existing handler imports. Registering an action does not make anything call it: say in your Discussion what will propose it.

### In-process plugins

A plugin is a package under `orchestrator/plugins/`. It subscribes to events with `hooks.register`, and may export a FastAPI `router`. The loader runs a plugin **only when its name is listed in `FIRST_PARTY_PLUGINS`** (`orchestrator/plugins/__init__.py`); any other directory is refused at start-up, because in-process code has the full privileges of Core. An extension written outside this repository is a capability service, not a plugin.

```python
# orchestrator/plugins/my_plugin/__init__.py

import logging

from events import Event
from fastapi import APIRouter
from hooks import register

_log = logging.getLogger(__name__)
router = APIRouter(prefix="/my-plugin")


def _on_document_ingested(file_path: str, chunk_count: int, **kwargs) -> None:
    _log.info("ingested %s (%d chunks)", file_path, chunk_count)


register(Event.DOCUMENT_INGESTED, _on_document_ingested)


@router.get("/status")
def status():
    return {"plugin": "my_plugin", "status": "ok"}
```

Event callbacks receive keyword arguments; keep `**kwargs` so that a new argument does not break your callback. An exception in a callback is logged and swallowed. Plugins import from `ports/`, `models/`, `events.py` and `hooks.py`, not from `services/` or `adapters/`. A working template is in [`examples/example_plugin/`](examples/example_plugin/README.md).

## Feature flags

Experimental subsystems merge **disabled by default** behind an environment variable, so the code is built, tested and reviewable without reaching users early.

Flags live in `orchestrator/features.py`. To add one:

1. Append a `FeatureFlag` to `_FLAG_LIST` (keep it alphabetical by `key`):

   ```python
   from features import FeatureFlag

   FeatureFlag(
       key="MY_FEATURE",
       description="What it controls, and the issue or pull request that introduced it.",
   )
   ```

   The environment variable is `LUMOGIS_FF_` + `key` (here `LUMOGIS_FF_MY_FEATURE`). All flags default to `False`; a flag is on only when its variable is `true`, `1`, `yes` or `on`.

2. Gate the experimental code path:

   ```python
   import features

   if features.is_enabled("MY_FEATURE"):
       ...  # experimental path
   ```

   `is_enabled()` raises `UnknownFeatureFlag` for a key that is not registered, so a typo fails loudly.

3. Document the variable (commented, defaulting to `false`) in `config/test.env.example`, under "Experimental feature flags". **Never** set a flag to `true` in the default `docker-compose.yml`.

A flag read by more than one process must parse the same way in each. When a gate is repeated outside this module (for example in a separate service), pin the two parsers together with a shared test of truthy values (`LUMOGIS_FF_TEMPORAL_KG` is the precedent).

Admins can see every flag and its state at `GET /api/v1/admin/feature-flags`.
