# ADR-337: Chat Stop closes the chat generator, so the model stops generating

**Status:** Finalised
**Created:** 2026-12-13
**Last updated:** 2026-12-13
**Decided by:** exploration (claude-opus-5-5); revised in plan review, round 1
**Finalised by:** verification 2026-12-13 (claude-opus-5-5)

**Linear:** LUM-1055

## Context

A chat answer streams from `POST /api/v1/chat/completions` through a chain of sync generators: SSE framing, the turn recorder that saves the answer ([ADR 281](281-lum-994-chats-saved-on-server.md)), the documents step, the agent loop, the circuit breaker, the egress guard, and the model adapter. Starlette steps the chain in worker threads. Since LUM-1015, a Stop or a client disconnect abandons the worker that is inside `next()`, so the response can end and save the partial answer straight away. Nothing ever closed the generator chain, so the HTTP stream to the model stayed open. On a CPU-only Ollama (one slot, the default household install), the model kept generating for about 35 s after a Stop, and the next question waited behind it. On a cloud model the provider kept billing tokens. LUM-1041 already made the adapter close its HTTP stream when its generator is closed (a follow-up abort freed Ollama in 1.0 s), so only the chat path's close was missing.

Three things make the close non-trivial:
1. The abandoned worker is usually still inside `next()`, and closing a generator from another thread at that moment fails with "generator already executing".
2. Starlette does not close a body iterator that is suspended at `yield` when the client goes away.
3. The turn recorder keeps a reference to its source, so closing the outer generator never reached the adapter on the saved-chat path, which is the one Lumogis Web uses.

## Decision

After a Stop or a disconnect, the response's own teardown closes the chat generator chain, and only when no other thread is running it. If a worker is still inside `next()`, that worker closes the generator as soon as the call returns. Otherwise a short-lived thread closes it, and the response teardown does not wait for it. The turn recorder closes its source in its own iteration path, never from the save. The documents step that is put in front of the model's events is a closeable generator. Closing travels down to the adapter, which closes the HTTP stream, and the model stops. The ADR 281 save is unchanged: a Stop still saves the partial answer with status `stopped`, because a closed generator is neither an error nor a normal end.

## Alternatives Considered

- **Close directly from the event loop on Stop:** fails with "generator already executing" in the common case where a worker is mid-`next()`, and still does not reach the adapter through the recorder.
- **One lock shared by `next()` and `close()`, with a background closer thread:** correct, but each Stop during a long prompt prefill parks a second thread until the prefill ends.
- **Rely on garbage collection:** not deterministic, and the recorder keeps the generator alive as long as the response lives.
- **Close the HTTP response from another thread through a new cancel argument on the LLM port:** would also interrupt a Stop during prefill, but it is a port change across all adapters, and a cross-thread close of a sync HTTP read is not documented as safe.
- **Async streaming end to end:** a rewrite of the agent loop, the wrappers and every adapter for one bug.

## Consequences

- A Stop during generation frees the model within about a token. On a CPU-only box the next question no longer waits about 35 s, and a cloud model stops billing.
- A Stop **during prefill**, or while a tool call is running, frees the model only when that step returns (for a local model usually at the first token). This is the same limit follow-up suggestions have. Removing it would need a cancel path on the LLM port.
- Every generator added to the chat event chain in future must pass `close()` on to what it wraps: iterate with a plain loop and close what it wraps in its own `finally`, catching and logging a failure. (`yield from` passes the close on, but lets an error raised during the wrapped generator's teardown escape.) A route-level test pins that a disconnect reaches the adapter's close.
- The turn recorder's rule is unchanged: saving never touches the source generator. Only the iterating path closes it.
- The legacy OpenAI-compatible `/v1/chat/completions` stream (legacy LibreChat profile only, [ADR 262](262-lum-980-install-from-published-images.md)) is not changed: after a disconnect its chain closes only when the cycle collector runs. A comment at its `StreamingResponse` records this.
- This answers ADR 281's open question (does Stop free Ollama?): it now does, during generation.

## Revisit conditions

- If the LLM port gains a per-call timeout or cancel handle (kept as an option in the follow-up-suggestions work), use it to cover Stop during prefill and drop the "lands at the first token" limit.
- If the chat path moves to async model clients, replace the worker-thread close with task cancellation.
- If a future Starlette closes sync or async body iterators on disconnect, the response-level trigger may become redundant. Keep the test either way.
- If live measurement after a Stop during generation still shows the model busy for more than about 2 s, the close is not reaching the adapter. Re-check the chain for a wrapper that holds a reference.

## Implementation notes

- `orchestrator/routes/api_v1/chat.py`: `_AbandonableSteps` steps the sync chain one `next()` at a time and owns the close. One lock guards its flags and is never held across `next()` or `close()`. `abandon()` leaves the close to the in-flight step, or starts a `lumogis-chat-close` daemon thread in a copy of the request's context, or closes inline when no thread can be started. A step that starts after Stop never advances the model. `_iterate_abandonable` steps through it and calls `abandon()` in a `finally`.
- `_ClosingStreamingResponse` closes the body iterator in its shielded `finally` and then runs `on_close`. `_SavingStreamingResponse` (the saved turn) is its subclass; a chat without `conversation_id` uses the base class.
- `_TurnRecorder.__iter__` closes its source in a `finally`. `_prepend_events` replaces `itertools.chain` for the documents step. Every close in the chain goes through `_close_quietly`, which logs a failure by exception class name only and never raises.
- `stream_completion`'s frame holds the only reference to the recorder's iterator and the prepend, so closing it finalises them by reference count. A comment at the call site says not to store them anywhere else.
- Proved on Starlette 1.10.0, uvicorn 0.34.0 (ASGI spec 2.3, so production takes Starlette's task-group branch), CPython 3.12, with the cycle collector off in the route-level tests.

## Status history
- 2026-12-13: Drafted in exploration.
- 2026-12-13: Revised in plan review, round 1: the idle close runs on a short-lived thread (not a pooled worker call), and wrappers close what they wrap with a plain loop and a guarded close rather than `yield from`, so a teardown error cannot escape. The decision itself is unchanged.
- 2026-12-13: Finalised by verification. The implementation confirmed the decision; the legacy-route limit and the implementation notes were added.
