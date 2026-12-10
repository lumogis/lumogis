# ADR-331: Deleting from a vector collection that does not exist yet is not an error

**Status:** Finalised
**Created:** 2026-12-09
**Last updated:** 2026-12-09
**Decided by:** exploration (claude-opus-5-5), confirmed by planning, plan review and implementation
**Finalised by:** verification 2026-12-09 (claude-opus-5-5)

**Linear:** LUM-1075

## Context

Qdrant collections are created only when the embedder first answers, because their vector size comes from the embedder. On a stack where no embedder has ever run, the `conversations` collection does not exist. Deleting a point from it makes Qdrant answer 404 ("Collection … doesn't exist"), and the Qdrant adapter passed that error up. The note purge paths count any error as a failed delete. As a result a note could not be deleted (503 `note_delete_unavailable`), and a note switched out of chat stayed "catching up" while the sweep retried it forever. The chat purge had the same fault. The decision on note delete ([ADR 325](325-lum-977-notes-in-chat-on-save.md) decision 9) refuses a delete only when a point cannot be deleted, and a missing collection holds no point. The test fake for the vector store already treated a missing collection as empty, so unit tests could not see the gap. [ADR 326](326-lum-977-notes-page-device-first-editor.md) recorded it as a known gap, and the browser tests for switch-off and delete skipped on the slim CI stack because of it.

## Decision

`QdrantStore.delete` and `QdrantStore.delete_where` treat a 404 from Qdrant as "nothing to delete" only when `collection_exists` then confirms that the collection is missing. Every other error is re-raised unchanged: other statuses, including 5xx; connection errors; a 404 for a collection that does exist; and a failing `exists` check (the original 404 is raised, not the check's error). `delete_where` still validates its filter before any call to Qdrant. The no-op logs at DEBUG, because it is the normal state on a stack without an embedder. The `VectorStore` port documents the rule: deleting from a collection that does not exist is a no-op, and an unreachable or failing store still raises. Services keep their error handling and never see Qdrant exception types.

## Alternatives Considered

- **Catch the 404 in the two note purge functions only:** it leaves the chat purge and other delete callers with the same fault, and it makes services depend on one backend's exception class.
- **Check whether the collection exists before every delete:** correct, but it adds a round trip to every normal delete, including per-chunk purge loops, to handle a rare first-run state.
- **Create the collections at start-up without the embedder:** the vector size is not known until the embedder answers.
- **Skip the delete when the note's recall state says it never had a point:** the state cannot prove that (points can sit under earlier ids or arrive by import), and it does not help the chat purge.
- **Accept any 404, or match Qdrant's error text:** an unconfirmed 404 could hide a misrouted request, and the error wording is not a contract.

## Consequences

- Note delete and note switch-off work on a stack where no embedder has ever run. The browser tests for them (switch-off and delete on the notes page) run in the journey suite on every push, with no model; their skip is gone from the allow list. This closes the known gap recorded in ADR 326.
- The chat purge and its sweeper settle at once on such a stack, instead of retrying until they give up.
- Real Qdrant outages are still failures everywhere, so the note-delete rule of ADR 325 decision 9 is unchanged.
- The real adapter now matches the test fake, so purge unit tests describe production behaviour.
- Any future vector-store adapter must follow the documented no-op rule for missing collections.
- The extra `exists` call happens only on the 404 path; a successful delete makes no extra call.
- Reads (`count`, `search`, `scroll_collection`) on a missing collection are unchanged by this decision.

## Revisit conditions

- If the Qdrant client is switched to gRPC (`prefer_grpc`), the missing-collection error arrives as a gRPC `NOT_FOUND` and the check must be extended (noted in the adapter's `_collection_is_missing` docstring).
- If Lumogis starts dropping or recreating collections in production, confirm that a missing collection still means no points to keep.
- If Qdrant's `collection_exists` endpoint changes meaning or is removed in a client or server upgrade.

## Status history

- 2026-12-09: Draft created in exploration
- 2026-12-09: Finalised by verification — implementation confirmed decision (adapter, port docstrings, unit tests U1–U9, live tests L10–L13 red before the fix and green after)
