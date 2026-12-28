# ADR-422: Online models that work, and a clear message when one is retired

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning and plan review (claude-opus-5-6), with critiques by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1187
**Amends:** ADR 297 (how Lumogis answered)

## Context

Lumogis ships one model per online provider in `config/models.yaml`. By December 2026 the ones for Claude, Grok and Gemini no longer existed and ChatGPT's ends on 14 January 2027. Nothing noticed. A household saw "Sorry, something went wrong".

The newer models also take different requests. They think before every answer and count it against the answer's limit, Claude and OpenAI refuse a temperature, OpenAI wants another name for the limit, and Mistral sends its answer in parts.

## Decision

1. **Each entry names a model its provider serves**, in the same class as before: `claude-sonnet-5-6`, `gpt-6-luna`, `grok-4.7`, `gemini-3.8-flash`. `mistral-large-latest` and `sonar-pro` stay.
2. **The adapters send what these models accept.** Claude always gets 8,192 tokens of room for thinking on top of the answer's limit, and never a temperature. `api.openai.com` gets `max_completion_tokens` and no temperature. Two optional settings per entry cover the rest: `thinking_room` and `tools_reasoning_effort`.
3. **Claude's thinking blocks go back only together with the tools they were made with**, because Claude refuses them otherwise.
4. **A missing model gets its own sentence** in the chat: the provider no longer offers it, pick another one, an update usually brings the newer one. It does not count against the circuit breaker, which would hide that sentence after three tries. A model missing from this computer's Ollama gets a sentence of its own.
5. **An entry the household changed is never rewritten.** The household pays per model, so Lumogis does not choose another one for them. The upgrade page shows the full new entries to copy.
6. **A dated table fails CI** (`scripts/check_online_models.py`): 45 days before a known end date, and when a model has not been checked for about three months. A test keeps the table and `config/models.yaml` equal.
7. **The bundled Ollama address follows `OLLAMA_URL`.** The entry for the default local model asked the bundled container even when Ollama ran on the computer itself.

This replaces two statements of ADR 297: that the bundled Claude entry ships with thinking off until a live try, and that background calls never think. The model thinks on every call; the setting only decides whether Lumogis asks to see it.

## Alternatives Considered

- **Swap retired names while running:** changes what a household pays for without asking.
- **Ask each provider for its models at start:** needs keys, an online call at every start, and a choice nobody has made.
- **A live call in CI:** needs paid keys in the repository's settings.
- **OpenAI's larger models:** they call tools only through another API, which the adapter does not speak.

## Consequences

- An ordinary install gets working models with the update. Chats, keys and the household default go by the entry's name and stay.
- ChatGPT answers questions with tools without reasoning, because its model allows tools here only that way.
- CI turns red on a date, also for a change that has nothing to do with models.
- The requests follow the providers' documentation. No live call was made when this was decided.

## Revisit conditions

- The table asks for it. Perplexity comes first, on 31 January 2027: it has ended support for the API `sonar-pro` uses and still answers on it.
- A live try shows a provider wants something else.

## Status history

- 2026-12-25: Decided in planning; plan review made the room for Claude independent of the entry's settings
- 2026-12-25: Finalised by verification. Point 7 was added after the build
