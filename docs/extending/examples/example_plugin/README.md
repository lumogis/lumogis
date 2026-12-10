# Example plugin template

Minimal plugin for lumogis: subscribes to `Event.DOCUMENT_INGESTED`, logs each ingest, and exposes `GET /example/stats`.

**First-party only.** The loader runs a plugin only when its folder name is listed in `FIRST_PARTY_PLUGINS` (`orchestrator/plugins/__init__.py`); any other directory is refused at start-up. This template is for work on Core itself. To extend Lumogis from outside the repository, write a [capability service](../../capability-contract-v1.md).

## Use as a template

1. Copy this entire folder to `orchestrator/plugins/<your_name>/` (e.g. `orchestrator/plugins/myfeature/`).
2. Rename modules if you like; keep `__init__.py` with a `router` attribute if you add HTTP routes.
3. Add the folder name to `FIRST_PARTY_PLUGINS`.
4. Rebuild or restart the orchestrator (`docker compose up -d --build` or `make dev`).

## Verify

After ingesting a document:

```bash
curl -s http://localhost:8000/example/stats | python3 -m json.tool
```

You should see `documents_ingested` increment.

## Rules

- Import only from `events`, `hooks`, `ports`, `models`, and standard library / your deps.
- Do **not** import `services`, `adapters`, or `config` from plugins.

## More examples

See [ARCHITECTURE.md](../../../../ARCHITECTURE.md) and [Extending Core with code](../../code-extensions.md).
