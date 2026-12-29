# ADR-297: How Lumogis answered — thinking, steps, answering model and the long-chat warning
**Status:** Finalised
**Created:** 2026-11-25
**Last updated:** 2026-12-27 (amended)
**Decided by:** claude-opus-5-5 (exploration (LUM-1013)); revised in plan review (round 1); finalised by verification
**Linear:** LUM-1013
**Builds on:** ADR 281 (chats saved on the server, single writer), ADR 287 (chat basics), ADR 039 (injection envelope, unchanged).

## Context

Lumogis Web saves chats on the server (LUM-994, ADR 281), draws answers with its own renderer (LUM-1015, ADR 287), and runs local models at the real context size (LUM-974). An answer still hides how it was made:
- Claude thinking is never requested.
- A local reasoning model on Ollama either loses its reasoning (Ollama's `/v1` sends it in a non-standard `delta.reasoning` field the adapter ignores) or shows raw `<think>` text inside the answer.
- Tool calls leave no trace.
- A past answer does not say which model wrote it.
- A long chat is trimmed quietly (`truncate_messages`).

Constraints:
- Claude's thinking configuration differs per model generation: `budget_tokens` on Sonnet 4, adaptive on 4.6+, always on with hidden text by default on 5.x. During tool use the thinking blocks must be sent back unchanged.
- Thinking can quote document text, so it must never reach memory, summaries or the knowledge graph.
- Every new message field goes through LUM-994's single writer (`begin_turn` / `finish_turn`).

## Decision

**Event model.** Each adapter separates thinking and emits it as a new `LLMEvent(type="thinking")`, never as answer text:
- Anthropic: `thinking_delta`.
- OpenAI-compatible: `delta.reasoning` / `reasoning_content`, plus an inline `<think>…</think>` splitter that applies only when the answer opens with the tag.
- The loop forwards it as `StreamEvent("thinking")`, and the route sends it as `lumogis.thinking` on empty-delta SSE chunks.
- `chat_stream` gains `thinking: bool = False`. The two wrappers (`egress_guard`, `circuit_breaker`) forward it. Only the chat loop sets it, so background `chat()` calls never think.

**Claude thinking.** It is declared per model in `config/models.yaml` (`thinking: off | budget | adaptive`, `thinking_budget`; Claude `effort` is not read). The bundled `claude` entry uses `budget` only once a live call has shown that Anthropic accepts the tool-turn replay; until then it ships `off` with a one-line opt-in. If Anthropic refuses a thinking request, the adapter retries once without thinking and stops asking for that adapter instance (`model_thinking_rejected`). With thinking on, the stream call's `max_tokens` grows by the thinking allowance. On tool turns the adapter returns the final content blocks as opaque `provider_blocks` on the `end` event whenever they hold a thinking block, requested or not. The loop keeps them on that request's in-memory assistant message, and the Anthropic adapter replays them verbatim. They are never saved.

**Steps.** The loop records one step per dispatched tool call (`tool`, plain `label`, `write`, `ran`). The route adds a documents step from the turn's citations (`count`). Steps are sent as `lumogis.step`. Tool arguments and results are never recorded.

**Storage.** Migration 093 adds `web_messages.thinking text NULL` (capped at 32,000 characters) and `web_messages.steps jsonb NULL` (at most 20 entries), written by `finish_turn` from `_TurnRecorder`. Every reader that feeds summaries, memory, entity extraction, continue seeds or history reads `content` only, so thinking never reaches them. Shared transcripts carry steps but not thinking. The member's own export includes both.

**Answering model.** It is the already-saved `web_messages.model`, made to equal the model the loop actually ran. The Web draws it as "Local · {label}" or "{label} · online".

**Long-chat warning.** Core reports `lumogis.context = {history_dropped, history_share}` on the first chunk. `history_share` is measured against one fixed reference, the history slice of a plain turn on that model (`0.58 × budget − member instructions`), because each builder's own slice differs (0.58 plain, 0.175 with attachments, 0.35 for scoped document chat). `history_dropped` is this turn's own fact. The Web shows a quiet notice at `history_share ≥ 0.85` (near) or `> 1` (over), sticky per chat for the page's life. A dropped message alone does not raise it. **Start a new chat with a summary** reuses `POST …/summarise` and the slice-1 continue seed.

**Settings.** A per-browser switch (default on, block collapsed) hides the Thinking block only.

## Alternatives Considered

- **Thinking kept in the answer text with tags (Open WebUI pattern):** it would flow into summaries, memory, the knowledge graph and history replay.
- **Native Ollama `/api/chat` adapter:** declined by LUM-974 as a second protocol on the hottest path. `/v1` already carries `delta.reasoning`.
- **Inferring Claude's thinking form from the model id:** breaks on renames and proxy aliases.
- **Asking the Anthropic Models API:** a new provider call that fails behind LiteLLM. Kept as a Later option.
- **Thinking shown live only, not saved:** it vanishes seconds after the answer (the live turn is replaced by the saved row) and on reload.
- **Browser-side token estimate for the warning:** it cannot see the system text, injected context, member instructions or photos.
- **Household-wide admin switch:** an API and admin UI for a display preference nobody asked to centralise.

## Consequences

- **Easier:**
  - Every downstream reader stays correct without filters, because thinking is never in `content`.
  - A new provider's reasoning format is one adapter change.
  - The per-answer step record (with `write`) enables the "warn before regenerating an answer that ran a write tool" follow-up from LUM-1015.
  - The context signal is reusable by a later context inspector or compaction.
- **Harder:**
  - Every Claude entry in `models.yaml` needs the right `thinking:` value. A wrong value draws a 400 that mentions thinking; the adapter then answers without thinking and logs `model_thinking_rejected` once per adapter instance.
  - Thinking costs output tokens on the household's Claude key.
  - Thinking and steps are in the member's export and in an admin's export made on the member's behalf, like every `web_messages` row. There is no omit flag. Deleting a chat removes them (cascade).
  - Anything that copies or projects `web_messages` must handle two more columns: fork, branches, export and temporary chat (LUM-1014), and the shared transcript (LUM-594).
- **Future chunks must know:**
  - `LLMEvent` consumers ignore unknown types.
  - `provider_blocks` live for one request only.
  - `thinking` is display data. Using it as memory needs a new decision.
  - Legacy `/v1` clients receive `lumogis.thinking` / `lumogis.step` and ignore them.

## Implementation notes (verified 2026-11-25)

- **Bundled `claude` ships `thinking: "off"`.** The dev stack had no Anthropic key, so the live tool-turn replay (plan Pass 0 step 4 (a)–(c)) is an owner proof. The value is quoted because YAML 1.1 reads a bare `off` as `false`; the adapter also takes `False` as off. The generation mapping in the `models.yaml` comment is marked unverified as of 2026-11-25.
- **Ollama recorded live:** Ollama 0.20.3 on `/v1` sends reasoning in `delta.reasoning` for `qwen3:0.6b` and `deepseek-r1:1.5b`. Neither emitted inline `<think>`, so the inline fixture is hand-built from the recording.
- **Steps:** one per dispatched tool call (`tool`, `label`, `write`, `ran`). `ran` is false only when the loop refused the call (not offered on a photo turn, invalid arguments, chain cap spent); a refusal inside the tool counts as run. Core-written labels only: a capability tool is always "Used a connected tool". A name that neither Core nor a capability defines is model text, so its step keeps `tool: null` and the label "Used a tool", with `write: true` (the safe side for a later regenerate warning). Documents steps: "Searched your documents" (distinct documents among the citations that are not this turn's attachments) and "Read your attached files" (the attachments the injection read any text of, from its attachment report).
- **Capability routes in streamed turns (pre-existing bug, fixed):** each `next()` of a streamed `ask_stream` runs in its own context copy, so `OOP_TOOL_ROUTES` set in the first step was gone by the time a tool dispatched after any streamed text. The routes are now pinned on `SessionParams.oop_routes` and set only around each dispatch step (`oop_routes_scope`), with no `yield` inside.
- **Import (pre-existing bug, fixed):** `web_messages` jsonb columns (`source_refs`, `steps`) are wrapped in `psycopg2.extras.Json` on a per-user archive import. Before, every answer with sources was skipped.
- **Limits:** one home in `models/api_v1.py` (`THINKING_MAX_CHARS = 32_000`, `STEPS_MAX = 20`). Migration 093's CHECKs (32,001 for the "…" suffix, 20) are pinned to them by a test.
- **`/continue` `summary_only`:** an empty summary returns 409 with body `{"detail": {"error": "summary_not_ready"}}` (FastAPI's wrapping, as on the other routes).
- **Long-chat notice:** page state only. Core stores no fit, so a reopened chat shows no notice until its next turn.

## Revisit conditions

- Ollama drops or renames `delta.reasoning` on `/v1`, or Lumogis moves Ollama to native `/api/chat` (the LUM-974 revisit): move the separation to `message.thinking`.
- Households configure several Claude generations and get the `thinking:` value wrong (support reports or 400s in logs): read the capability from the Models API (B3).
- Thomas decides thinking may inform memory or summaries: read the `thinking` column explicitly in that job; never merge it into `content`.
- Saved thinking proves too large or sensitive (for example in exports or backups): switch to steps-only storage (C2) with a client-side live map.
- A household asks for an admin-wide "never show thinking": add the Core setting (E2).

## Status history
- 2026-11-25: Draft created in exploration
- 2026-11-25: Revised during plan review (round 1). (1) The bundled `claude` thinks by default only after a live replay proof, with a retry-without-thinking fallback; the critique showed a default-on setting with an unproven replay and no degraded mode could break every Claude tool turn. (2) `provider_blocks` are kept whenever the response holds thinking blocks, not only when thinking was requested. (3) `history_share` is measured against the plain-turn reference, and the notice no longer fires on a dropped message alone; the per-builder slices made the old signal jump between turns of one chat. (4) Admin-export inclusion recorded as a Consequence.
- 2026-11-25: Finalised by verification. The implementation confirmed the decision. The bundled `claude` ships `off` pending the live replay proof; implementation notes added.
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-25: Amended. A model error is marked on the stream: its sentence stays in `delta.content`, and the same chunk carries `lumogis.error: true`. Lumogis Web treats it as a failed answer; other clients read it as before (LUM-1188).
- 2026-12-25: Amended by ADR 422: the bundled Claude model always thinks, so its entry ships `adaptive`, and background calls think too
- 2026-12-27: Amended. Before a round of calls in which one may write, Core sends `lumogis.action_started: true` on an empty-delta chunk. It means "may have started", never that an action ran: a step still says that. It is not saved, and carries no tool name (LUM-1191).
