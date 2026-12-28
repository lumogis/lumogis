# ADR-404: MCP tools give typed results and clear errors, and run beside the web app

**Status:** Finalised
**Created:** 2026-12-24
**Last updated:** 2026-12-24
**Decided by:** Thomas (2026-12-23: this step now, the move to SDK 2.x later)
**Finalised by:** verification 2026-12-24 (claude-opus-5-6)
**Linear:** LUM-973
**Related:** ADR-127 (tool annotations), ADR-128 and ADR-129 (write tools), ADR-132 (Origin guard), ADR-135 (stdio bridge)

## Context
The MCP tools published no output schema, so an AI tool had to guess what an answer holds. An unexpected failure handed the model the raw error text, database address and query included. The SDK (1.x) runs plain functions on the event loop, so one slow `add_memory` stopped all of Core. The newest MCP revision (2026-07-28) needs SDK 2.x, which hides every error text except `ToolError`.

## Decision
- **Every tool is registered through one wrapper** (`services/mcp_tool_runner.py`). It runs the tool in a worker thread, checks the result against its model and words the errors.
- **Results are typed.** Each tool publishes a title and an output schema. The text answer holds the same data, because some clients show the model only the text.
- **Two kinds of errors.** What the caller can fix is a `ToolInputError` or a refused input model, and the model reads it. Everything else becomes one short sentence; for a write it adds that part of it may be saved. The detail goes to the log, without the text of validation and database errors, which can quote a member's content.
- **One write per member at a time,** and at most four reads and two writes together. Two corrections of one memory at once would leave two current memories.
- **`recall` refuses** an unknown bank, an unreadable `as_of`, and a list with only unknown strategies, instead of answering with nothing found.
- **Loopback only, now stated explicitly:** `localhost`, `127.0.0.1` and `[::1]`, with or without a port.
- **The `/capabilities` manifest stays written by hand.** It is a public contract that must not move with a library version; a test keeps it in step with the result models.
- **SDK 1.x stays for now.** SDK 2.x follows when an AI tool in use needs the 2026-07-28 revision, or when support for 1.x ends.

## Alternatives considered
- **SDK 2.x at once:** not chosen; members would notice nothing, and Core, the graph service and the bridge would have to move together.
- **Threads without a write lock:** not chosen; a client that times out and retries would store things twice.
- **Building the manifest from the models:** not chosen, see above.
- **Resource links instead of full memories in `recall`:** not chosen; a second read path with its own checks for a gain nobody has measured.

## Consequences
**Easier:** AI tools can act on a refused call, the web app stays usable during a slow tool call, and the later SDK move has its error handling ready.
**Harder:** a new tool needs a result model. A member's next write waits for the one before, which can include a model call.
**Future work must know:** raise `ToolInputError` only with text written for the model. Services still log database errors of their own in a few places. Core, the graph service and the bridge share one test environment, so their SDK versions must match.

## Revisit conditions
- An AI tool in use needs the 2026-07-28 revision, or the SDK announces the end of 1.x.
- AI tools on other computers should reach `/mcp/` (LUM-26).

## Tracker linkage
- LUM-973 (stays open for the SDK move). Related: LUM-26, LUM-133, LUM-1130.

## Testing retrospective
- Real client sessions against the server, 20 parallel calls with different tokens, and the stdio bridge as a subprocess. Both write races and joining an entry by its other name ran on a real Postgres.
- Reviews found what the tests had missed: a database error quoting a memory in the log, and the reranker model loading once per parallel call.
- Not tried: Claude Desktop, Cursor, and a full installation behind the bundled web server.

## Status history
- 2026-12-24: Finalised by verification.
