# ADR-283: How the context size reaches Ollama, and what happens to broken tool calls and cut-off answers
**Status:** Finalised
**Created:** 2026-11-23
**Last updated:** 2026-12-28
**Decided by:** claude-opus-5-5 (exploration (LUM-974)); revised at plan review (round 1); finalised by verification
**Linear:** LUM-974

## Context
Lumogis talks to Ollama on its OpenAI-compatible `/v1` endpoint (`orchestrator/adapters/openai_llm.py`). It planned prompts against `context_budget: 8192` for the default `llama3.2:3b` and sent `extra_body.options.num_ctx`. A live check on the pinned `ollama/ollama:0.20.3` showed `/v1` ignores that option. Ollama therefore ran at its VRAM default (4096 below 24 GiB VRAM, i.e. every CPU-only household box) and silently dropped whole oldest messages (HTTP 200, `prompt_tokens` 26 for a 7,458-token prompt). Models pulled from the dashboard got a 2048 budget and no context setting. A tool call whose arguments did not parse ran with `{}`, unlogged. `finish_reason == "length"` was reported as `"stop"`, so background tasks parsed half answers. LUM-974 asked for one mechanism that makes Core's budget and Ollama's real context agree, and for these silent losses to become visible.

## Decision
Set the context size **on the Ollama server** with `OLLAMA_CONTEXT_LENGTH` (`docker-compose.yml`, default `${OLLAMA_CONTEXT_LENGTH:-8192}`, flowing into the Release compose unchanged). Core reads **the same variable** (`config.get_ollama_context_length()`) as the basis of every Ollama model's planning budget: `services/context_budget.get_budget()` caps `models.yaml` budgets at the planning ceiling, and dynamically pulled models get it instead of 2048. The ignored `extra_body.options.num_ctx` is removed. A set-but-unparseable value makes Core assume 4096 (what Ollama then runs); a value below 2048 is honoured with a warning.

The planning ceiling is `OLLAMA_CONTEXT_LENGTH × 0.75` (`config._OLLAMA_PLANNING_FACTOR`). Core plans in chars/4 estimated tokens; Pass 0 measured the estimate at 0.872× the real count on an English household chat and 0.8499× on a German one, below the plan's 0.85 threshold.

One predicate, `config.is_ollama_config(cfg)`, answers "does this model run on Ollama" for budgets, LibreChat labels and admin discovery. `get_llm_provider` passes `is_ollama=is_ollama_config(cfg) and not proxy` to `OpenAILLM`, so an Ollama at an IP address is Ollama for the adapter too, and an Ollama behind a LiteLLM `proxy_url` is not.

Tool calls whose arguments are not a JSON object, or lack a key the tool's schema marks `required`, or come from a response cut off at `max_tokens`, are **not executed**: the adapter marks unparseable arguments (`LLMToolCall.argument_error`), the tool loop (`loop._tool_result`) returns a retryable error tool result that names only tools Core sent, and a warning is logged without the raw arguments. A `"length"` response never dispatches its calls in either loop path and leaves no call without a result in the history.

`finish_reason == "length"` (OpenAI-compatible) and `stop_reason == "max_tokens"` (Anthropic) become the canonical `stop_reason` `"length"`. It and a `/v1` prompt-shortfall check (`prompt_tokens < 0.5 ×` Core's estimate, estimate ≥ 512) are **logged** from `services/llm_truncation.py` (`llm_output_truncated`, `llm_prompt_truncated`, `llm_tool_arguments_invalid`); no in-process counters until LUM-1013 gives them a reader. On Ollama the stream adapter requests `stream_options.include_usage` and reads past the finish chunk to get the usage; a transport error after the finish chunk keeps the answer. Background tasks that parse JSON treat `"length"` as a failed attempt (`require_complete`), except entity extraction (see Status history, 2026-12-28); the session summary keeps a complete leading `summary` string; the weekly review keeps its prose; the bounded composer completions return blank.

Ollama calls get a 300 s client timeout (connect 10 s) and no SDK retries; cloud calls keep 120 s.

## Alternatives Considered
- **Native `/api/chat` adapter with per-request `options.num_ctx` and `truncate: false`.** It is the only way to make overflow an error, but it means a second protocol on the hottest path (days of work). Per-model sizes also reload the runner whenever a `/v1` client (optional LibreChat, LiteLLM overlay) disagrees; this was observed live.
- **Per-model Modelfile variants (`PARAMETER num_ctx`).** They do nothing for dashboard-pulled models, put duplicate names in the picker, and must be recreated after a reset.
- **Detect truncation only.** It leaves the default chat at half its planned context.
- **In-process counters now.** Dropped at arbitration: nothing would read them before LUM-1013.
- **Raise from the adapter on truncation.** Rejected: the circuit breaker counts adapter exceptions, so a healthy model would trip it, and chat would lose its text.

## Consequences
- Easier: one number in `.env` governs both containers. Release and checkout installs get it through the generated compose. Every Ollama client shares one runner size (no reloads). Pulled models get a real budget.
- Cost: about +448 MiB RAM while `llama3.2:3b` is loaded (KV cache 4096 → 8192, computed). Pass 0 validated the formula exactly on `llama3.2:1b` (+128 MiB measured and computed); the 3B figure itself was not measured on the dev host. About 1 GiB of KV for an 8B model at 8192 (LUM-1008). The embedding model's context is capped by its training (2048) and its vectors are unchanged (measured).
- Cost: a full prompt now runs in full, so time to first token grows on CPU. Pass 0 measured a median of 88 s for 7,057 real tokens on `llama3.2:1b` (shared Ryzen VM); the 3B model scales to roughly 230 s, inside the 300 s timeout but close to it. Slower hardware can exceed it; LUM-1008 sees more hardware.
- Harder or impossible: per-model context sizes on Ollama (one size for all until the native adapter is revisited). Users who run their own Ollama outside our compose must set the variable themselves; a startup log line and the env templates say so. Big-GPU users lose Ollama's automatic 32k/256k default unless they raise the variable.
- Not guaranteed: Core still plans in estimated tokens, so a chat planned near the ceiling can overflow by a little; the shortfall check catches only drops of more than half the prompt. Only a real tokenizer closes this.
- A JSON background task discards a complete answer that still ran into `max_tokens` (refuse on `"length"`, not parse first). LUM-975's typed retries own any smarter policy.
- Future chunks: LUM-1013 adds counting inside the `llm_truncation.record_*` functions and reads the `"length"` stop reason. LUM-975's typed failures include output truncation (`LLMOutputTruncated`). Any new adapter must set `LLMToolCall.argument_error` instead of substituting `{}`, and must report a cut-off response as `"length"`, or a cut tool call may run. New Ollama-only request shaping keys on `OpenAILLM(is_ollama=…)`, not the URL.

## Revisit conditions
- Ollama's `/v1` endpoint starts honouring `num_ctx` or gains a `truncate` switch: drop the shortfall heuristic, or move the size back to the request.
- Lumogis needs different context sizes per local model (e.g. a long-context model next to the 3B default), or wants overflow to fail loudly: build the native `/api/chat` adapter with `truncate: false`.
- The default model changes (LUM-1008) or measured RAM on the 3B model differs from +~448 MiB by more than 25%: re-pick the default value.
- Core gains a real tokenizer for local models: tighten or remove the 0.5 shortfall ratio and the 0.75 planning factor.

## Status history
- 2026-11-23: Draft created in exploration
- 2026-11-23: Revised during plan review (round 1) — in-process counters dropped (no reader before LUM-1013; log lines only); the not-executed rule widened to missing required keys and cut-off responses; background `length` policy split by caller kind; planning factor and Ollama timeout added. The Option A decision (context size on the server, same variable as Core's ceiling) is unchanged.
- 2026-11-23: Finalised by verification — implementation confirmed decision. Pass 0 picked factor 0.75 and kept the shortfall check (Ollama 0.20.3 counts cached prompt tokens and sends the stream usage chunk). One addition from the implementation review: Ollama clients run with `max_retries=0`, so a timed-out request is not resent twice.
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-28: One exception added: entity extraction keeps the complete items of a cut-off reply whose name stands in the text, one per name. Documents, chat summaries, queued extraction and the MCP write path store them; a document then prunes no links. Learn still treats the reply as failed and tries again. The small model often lists too much, and the 0.18.0 release smoke got no entry at all from its document.
