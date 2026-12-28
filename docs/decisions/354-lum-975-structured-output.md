# ADR-354: One structured-output helper for background model tasks

**Status:** Finalised
**Created:** 2026-12-16
**Last updated:** 2026-12-28
**Decided by:** exploration (claude-opus-5-5); revised in plan review (rounds 1 and 2)
**Finalised by:** verification 2026-12-16 (claude-opus-5-5)
**Linear:** LUM-975

## Context

Lumogis runs seven JSON-producing model tasks (eight call paths: signal enrichment and the email category share one task with two paths), mostly on a small local model (`llama3.2:3b`, ADR 286):
- entity extraction (also used by Learn from this note);
- relation extraction;
- signal enrichment, including the email category;
- the session summary;
- temporal extraction;
- the temporal judge;
- chat follow-up suggestions.

Each asked for JSON in its prompt and parsed free text its own way. When a reply was not JSON, or used a word outside an allowlist, the job silently produced nothing or a degraded result, and nobody could see how often that happened.

Part of the ground was already laid:
- `services/llm_json.py` strips code fences and salvages broken arrays;
- `services/llm_truncation.py` owns `LLMOutputTruncated` and the "refuse a cut-off JSON answer" rule (ADR 283);
- `LLMProvider.chat` gained an optional `temperature` keyword that wrappers forward only when set (LUM-1063).

Constraints that shaped the decision:
- no new dependency or service;
- one transport, so the circuit-breaker and egress-guard wrapper chain stays in force;
- cloud reasoning models reject unexpected parameters;
- Ollama's JSON-schema → grammar converter silently ignores what it can't express;
- on small models, constrained decoding can trade format errors for valid-but-wrong answers.

A live check on Ollama 0.20.3 (2026-12-16):
- the OpenAI-compatible `/v1` endpoint honours `response_format` `json_schema`, even against a prompt asking for YAML;
- native `format` gives the same result;
- JSON mode alone ignores enums;
- without a compact example in the prompt, the grammar lets the model spend about three times the tokens on whitespace.

## Decision

Add one optional port keyword, `LLMProvider.chat(..., response_schema=None)`. Wrappers forward it only when it is set, and an adapter that can't constrain ignores it. The OpenAI-compatible adapter sends it as `response_format` `json_schema` only when it talks to Ollama (`is_ollama`). If the server answers a constrained request with 400, 422 or 500, the adapter sends the same request once more without the schema and marks the reply `schema_rejected`, so a schema the runtime cannot compile never trips the circuit breaker by itself.

A new service, `services/structured_output.py`, provides `structured_call()` and a pure `parse_structured()`. They:
1. take the provider and the model the call site already resolved (each call site keeps its own routing and privacy rules, ADR 241);
2. send a grammar-safe schema generated from the task's Pydantic model when the task's constraint is on, with a compact one-line format example in that task's prompt;
3. refuse a cut-off answer, as ADR 283 requires (the session summary alone parses a cut-off reply once, then falls back to the summary text it can read);
4. parse the whole reply, then each top-level JSON object in text order (size-capped), then a task-supplied salvage function, then any top-level bare list, validating each candidate in turn and preferring one that carries a field the schema declares; text order is the rule the temporal parser already used, because small models append explanations after the answer;
5. validate with Pydantic, and on a malformed answer retry the way the task already did (entity extraction asks once more; the other tasks do not retry); a reask that shows the model its validation errors is available per task, never after a cut-off;
6. return a typed result (`ok`, `invalid_json`, `schema_mismatch`, `truncated`, `timeout`, `unavailable`, `error`);
7. count outcomes in-process per task, model and reason, with a content-free warning line, and show the counts read-only on the admin diagnostics API (`tasks[].structured_output`).

The counts never feed the circuit breaker. Every task moves to the helper unconstrained, with its current prompt, temperature, retry and input budget. Reply models never cut or reject what the old parsers kept (lengths, item shapes and enums go into the grammar only), so that path accepts at least what was accepted before, with two deliberate exceptions: a session summary that comes back as unusable JSON is stored empty instead of as raw JSON, and a provider error there is raised as a summary failure (the job failed before as well); and strict entity extraction reports a cut-off reply as "reply was not usable" instead of "model call failed". Three levers are switched on per task only from live numbers on the default model, each judged on its own: the schema constraint and a new temperature of 0.2 on a local-only task (each only when a 16-run check shows it no worse on failures and quality; an inconclusive result keeps it off), and the reask (only when replaying the task's failed answers shows it fixes more of them than asking again). Each lever is a code constant in its call-site module, and a test fails if one is switched on without a `# measured:` comment line directly above it. Tasks that a cloud model can serve send no temperature. The temporal judge keeps the provider default until its eval (LUM-947) measures it.

## Alternatives Considered

- **A native Ollama chat call with `format`:** same result in the live check, but a second transport outside the circuit-breaker and egress-guard wrappers that would duplicate the truncation checks.
- **Prompt-only parsing with a validation reask:** kept as the fallback for models the adapter can't constrain. On its own it leaves the format failures the grammar removes, and it doubles the cost of every failure.
- **JSON mode (`json_object`) only:** does not enforce enums or shape.
- **Cloud providers' structured outputs now:** only two tasks can reach a cloud model, and each provider has its own schema subset and its own 400s. Deferred behind a per-model opt-in.
- **instructor, LiteLLM, Outlines, XGrammar or PydanticAI as dependencies:** each adds a library or a torch-sized image for about a hundred lines of logic. The reask and lenient-parse ideas are re-implemented instead.
- **Model resolution inside the helper:** every call site resolves differently (strict extraction raises its own error, the email path pins an on-box model, the judge never falls back down its list), so moving it would change behaviour this decision does not ask to change.

## Consequences

- **Easier:**
  - Every JSON task has one failure vocabulary and one place to count failures.
  - Allowlists can become schema enums the runtime enforces, including per-call enums: a member's email categories, the given entity names, and the judge's candidate edge ids (at most 64 values of at most 200 characters; otherwise the field stays a capped string).
  - New JSON tasks (the agent's final step in LUM-76) register their reply model in `TASK_SCHEMAS` and get validation, counting and an optional reask for free.
  - The hand-rolled parsers are gone: the temporal plugin's first-value parser and three bare `json.loads` sites.
- **Harder:**
  - Every task schema must stay inside the grammar-safe subset: flat, inlined, no `anyOf` beside `properties`, integer-only bounds, no `format`, `maxItems`/`maxLength` everywhere, arrays wrapped in an object, evidence before verdict. A unit test lints them, per-call patches included.
  - A prompt or schema change to a task is a measured change, not a refactor.
  - Until the live check has run, the grammar exists but is off for every task, and its caps carry a "provisional: grammar size not measured" comment.
- **Future chunks must know:**
  - Any new `LLMProvider` wrapper (for example the sensitivity router) must forward `response_schema` when set.
  - Schema failures are deliberately not circuit-breaker failures.
  - The diagnostics `outcome` values are an API contract: adding one is additive, renaming one is breaking, and clients must tolerate an unknown one.
  - Don't send `tool_choice` to Ollama.
  - Don't send think-off with a format until it has been tested on that model (Ollama has ignored the format with thinking disabled).
  - The schema and enums are not a security boundary; the Python allowlists that protect the graph stay.

## Revisit conditions

- An Ollama upgrade past 0.20.3 changes `/v1` `response_format` handling, or the grammar converter starts supporting nested `$ref` and `anyOf`. Re-run the transport spike.
- The default local model becomes a thinking model (LUM-1085). Test the format with and without think-off before shipping.
- A task's live check shows the schema arm losing on quality (the constraint tax). That task stays prompt-only, and the reason is recorded here. If the grammar loses on most tasks, the decision's value is the parsing and the counts, which is an accepted outcome.
- `signal_enrichment` or `relation_extraction` is routinely served by a cloud model. Do the deferred cloud structured outputs.
- Lumogis runs more than one Core process. In-process counts are then per process.

## Status history
- 2026-12-16: Draft created in exploration
- 2026-12-16: Revised during plan review, round 1 — call sites keep model resolution (the helper takes a resolved model); no per-model opt-in file setting in this decision (deferred with cloud structured outputs); constraint and new temperatures off until measured, each judged alone; a rejected schema is retried once unconstrained; parsing tries every top-level JSON value instead of only the last.
- 2026-12-16: Revised during plan review, round 2 — top-level JSON values are tried in text order (last-to-first let a trailing note beat the answer); each task keeps its current retry, and the reask becomes a third lever switched on from numbers; reply models no longer cut fields, and the deliberate default-path changes are named.
- 2026-12-16: Finalised by verification — implementation confirmed the decision, with two deviations recorded: (1) a top-level bare list found inside other text is tried after the salvage function, because a well-formed list nested in a broken array's items (an `aliases` list) would otherwise shadow the salvage of the items around the slip; (2) the email path without categories (importance scoring) uses the email reply model with the category field removed from the grammar, so both email calls count under `email_classify`. The live check had not run at finalisation; every lever ships off.
- 2026-12-28: Entity extraction is a second exception to refusing a cut-off answer: its caller keeps the complete items whose name stands in the text (see ADR 283, Status history). The helper itself is unchanged.
