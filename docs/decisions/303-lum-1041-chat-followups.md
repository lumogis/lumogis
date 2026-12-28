# ADR-303: Suggested follow-up questions under the latest answer
**Status:** Finalised
**Created:** 2026-12-02
**Last updated:** 2026-12-02 (finalised by verification)
**Decided by:** claude-opus-5-5 (exploration (LUM-1041)); revised in plan review (round 1) and R2; finalised by verification
**Linear:** LUM-1041
**Builds on:** ADR 281 (chat save and Stop), ADR 297 (how Lumogis answered, thinking switch, LUM-1013), ADR 301 (MessageActions icon row, LUM-1047)

## Context

LUM-1041 adds up to three tappable follow-up questions under the latest chat answer, as Perplexity, ChatGPT, Copilot and Open WebUI do. The issue requires that the suggestions never slow the answer, can be switched off in Settings, show only on the latest answer, and never draw on another member's personal items. Three constraints shaped the options. First, on a home computer without a GPU a second model call competes with the next question on a one-slot Ollama, and it may evict the chat's cached prompt prefix. Second, the chat stream's save and Stop semantics (ADR 281) were just stabilised. Third, LUM-1047's icon row under the answer must keep its accessible names and specs.

## Decision

After an answer streams to completion, and only when the per-browser switch "Suggest follow-up questions" (Settings → Appearance, on by default) is on, Lumogis Web calls a new **`POST /api/v1/chat/followups`** with the answer's model, question and answer text. Core re-runs the chat route's model checks for this member (privacy mode, enabled model, provider). It makes one short `chat_stream` call (`max_tokens`≈160, `thinking=False`) with a fixed prompt holding only the question and the answer: **no retrieval, no tools, no memory, no history, no stored data**. It parses a JSON array with `services/llm_json.parse_json_list`, keeps at most three cleaned one-line suggestions (no URLs or email addresses), and always answers `200 { suggestions, skipped }`. Failure, timeout or a privacy block gives an empty list. The browser aborts the call on the first keystroke, send, regenerate, edit, branch or chat switch. Core watches `request.receive()` for the disconnect (`request.is_disconnected()` never reports it behind Core's two `BaseHTTPMiddleware` layers) and, when the client goes away or the deadline passes, stops the model call at its next token and closes the stream. A call still in Ollama's prefill cannot be stopped before its first token. The call runs on `services/local_llm_task`'s shared on-demand cap (with reply-draft and compose-refine), limited to 2 of its 3 permits so requested work always gets a permit (not Ollama time: on a CPU box a requested draft or refine can still queue behind a follow-up prefill, which Pass 0 measures and gates). One member has at most one running follow-up worker; a newer call cancels it and, if it is stuck in prefill, gets nothing rather than starting a second. Suggestions are not stored. They render as a short list under the `MessageActions` icon row on the latest complete answer of a writable chat, always in full (no clamp), and a tap sends the text as the next question. Search-grounded models (Perplexity) get none. Pass 0 (below) turned the slow-model rule on: Core skips local models that Ollama holds mostly in system memory (`/api/ps` `size_vram < 0.5 × size`, cached 60 s per model; not loaded or unreachable → not skipped), with `skipped: "slow_model"`. Local models also get shorter inputs (1,000 / 3,000 characters instead of 2,000 / 6,000).

## Alternatives Considered

- **Same stream, after the answer:** most cache-friendly, but it adds an "answer done, suggestions pending" phase to Stop, the watchdog and the ADR 281 save.
- **Appended to the answer by the answering model:** changes the answer (a non-goal) and is unreliable on small models.
- **A separate task model (ADR 241):** a second local model evicts the chat model on a home computer. Kept as a Later override.
- **Templates from sources or entities:** generic, and each name would need its own visibility check.
- **A per-member server-side switch or an admin switch:** the per-browser switch follows LUM-1013's thinking switch on the same page. The admin switch is Later.
- **Storing suggestions per message:** a migration for little value.

## Consequences

- The answer is complete and saved before any suggestion work starts, so suggestions cannot delay it. The chat route is unchanged.
- "Never from another member's personal items" holds by construction: the endpoint's only inputs are two strings from the member's own browser, and a test fails the call if any retrieval, memory, graph or tool entry point is touched.
- With the switch off there is no request, so there is no cost.
- Each answer can cost one extra short generation on the same model. An online model receives the question and answer a second time. A future sensitivity router (LUM-1046) must cover this call too. It already passes the same `resolve_model_for_request` checkpoint.
- Unlike the on-demand email helpers (`require_local_model`, LUM-684) and the background jobs of ADR 241's `tasks:`, follow-ups may go to an online model: the one the member chose for this answer, which already holds the same question and answer, under the same privacy-mode check. This is a deliberate exception, not a precedent for background work.
- A tap sends model-written text as a normal, tool-enabled turn. A suggestion steered by an injected document could ask for an action, and a connector the member set to DO would run it unasked. Accepted: the whole text is visible before the tap, ASK is the default, and hard limits apply. Filling the composer instead is the fallback if this proves wrong.
- A call stuck in prefill keeps its thread and its permits until its first token or the adapter's 300 s timeout; the deadline bounds the response, not that work. A per-call timeout on the LLM port is Later.
- On a CPU-only box the slow-model rule (on, per Pass 0) means no suggestions on local models, including the cycle 3 demo VM with `llama3.2:3b`. Pass 0 turns it on if the call slows the next answer, delays requested on-demand work (compose-refine, reply-draft), or arrives too late to be used (median > 20 s after a cut to the input).
- A follow-up shares the member's circuit breaker for that model; a real provider failure in a follow-up counts as one. Accepted: it runs right after the same breaker recorded the answer's success.
- Continue turns get no suggestions (their question is "Continue" and their answer only a tail).
- Core does not check that the posted text is a saved turn. The result is ephemeral and returns only to the same member, on a model they may already use.
- Reopened chats show no suggestions until the next answer.
- The parser is one more call site for LUM-975's structured-output helper.

## Revisit conditions

- Pass 0 shows abort-on-disconnect does not stop Ollama, or a suggestion call adds more than ~5 s to the next answer on the CPU VM → turn on the slow-model rule (already specified), and revisit the same-stream option (D1-A) for cache reuse.
- LUM-1046's router ships → route this call through it, or limit suggestions to local models in its mode.
- LUM-975's structured-output helper ships → move the parser to it.
- Fewer than 70% of calls return a usable suggestion on the default local model → revise the prompt, or consider a `tasks: chat_followups` override.
- Thomas wants suggestions on reopened chats → reconsider storing them (D6-B).

## Implementation notes (verified 2026-12-02)

- **Pass 0** (separate `lum1041-pass0` stack, `llama3.2:3b`, 6 CPUs, no GPU): abort during generation freed Ollama in 1.0 s; abort during prefill in 18.5–20 s, 7.5–9.5 s after the local input caps were lowered to 1,000 / 3,000; Core logged `outcome=cancelled` for every kill through Caddy. A follow-up between two answers raised the next answer's time to first token from a median 0.81 s to 48.25 s (also 47.8 s / 47.3 s when the follow-up was aborted 1 s before the next question at 5 s / 15 s): the follow-up's prompt evicts the chat's cached prefix on a one-slot Ollama. Suggestions arrived after a median 6.73 s (p100 7.29 s; `LOCAL_DEADLINE_S` stays 45). 17 of 20 quality pairs (85 %; dependent turns 5/5) gave at least one suggestion. Compose-refine within 15 s: 10/10 without, 7/10 with a follow-up in flight. → **slow-model rule on.**
- **Chat Stop (ADR 281 open question):** Ollama kept working 35–37.5 s after a chat Stop, because `_iterate_abandonable` abandons the worker without closing the generator. The adapter now closes its SDK stream when its generator is closed, but the chat path does not close it yet (Later in LUM-1041).
- The member slot is released from the worker future's done-callback, after `submit_bounded` returned the permits, so a newer call that wins the slot also finds a permit. All model checks, including `is_local_model` and the `/api/ps` probe, run in the thread pool. Any post-processing exception becomes an empty 200.
- `services/circuit_breaker.py` needed no change: closing a breaker-wrapped stream reaches the adapter (`test_breaker_wrapped_stream_close_reaches_adapter`).
- `routes/api_v1/chat.py`, `routes/chat.py` and `loop.py` are unchanged.

## Status history
- 2026-12-02: Draft created in exploration (headless, LUM-1041)
- 2026-12-02: Revised during plan review (round 1) — the disconnect is detected with a `receive()` watcher (a probe showed `is_disconnected()` never fires behind Core's middleware), so the Decision no longer claims Core closes the stream on every abort; the call shares `local_llm_task`'s cap; tap-to-send and the online-model exception are recorded as accepted consequences; search-grounded models are skipped.
- 2026-12-02: Revised during plan review (round 2) — the shared-cap wording now says requested work keeps a permit, not Ollama time (critique R2 D7-1), and the slow-model rule's triggers gained requested-work delay and a usefulness bound; one running worker per member is stated; the breaker sharing and the Continue-turn exclusion are recorded as consequences.
- 2026-12-02: Finalised by verification — implementation confirmed the decision; Pass 0 turned the slow-model rule on. Finalised copy at `docs/decisions/303-lum-1041-chat-followups.md` (with implementation notes).
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-11: Amended by [ADR 335](335-lum-1047-follow-up-hold-and-model-picker.md): a tap still sends; press and hold puts the suggestion in the typing box to edit and sends nothing.
