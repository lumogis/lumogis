# ADR-302: The looked-up block goes above the chat history
**Status:** Finalised
**Created:** 2026-12-02
**Last updated:** 2026-12-25 (amended)
**Decided by:** Thomas at planning (2026-12-01, "move the block before the history"); measured in Pass 0; gate re-worded by Thomas after the first live run (2026-12-02); finalised by verification
**Linear:** LUM-1054
**Amends:** [ADR 282](282-lum-1006-chat-context-injection-shape.md) (where the block sits; its Alternatives "the block at the top of the chat, where Ollama's front truncation drops it first" and its Consequence "front truncation drops it last"), [ADR 039](039-document-injection-sanitisation.md) (the envelope is no longer "just before the question"). Meets [ADR 300](300-lum-1044-hybrid-hits-dense-gate.md)'s revisit condition "ADR 282's block placement changes".

## Context

ADR 282 put the looked-up block (session memory, household documents, graph lines, attached files) in a user-role message right before the person's latest question. LUM-1054 found that when the person asks the same question again and the block is **unrelated** to it, a small local model reads the block as a new turn and the repeat as already answered, and restates the earlier answer ("As I mentioned earlier, …"). On llama3.2:3b about one run in two copied (0.77–0.96 word similarity); llama3.1:8b less often. Asking it to "answer in your own words" in the note did not change that. Merging the block into the question (what cloud providers get through the OpenAI-compatible adapter) copied more (0.92, 1.00, 0.63). Moving the block above the history did not copy (0.10, 0.06, 0.22).

Other tools (researched 2026-12-01): Khoj puts per-turn material right before the latest question (ADR 282's shape); Open WebUI merges it into the question by default or appends it to the system message; Jan and LibreChat inline file text into the turn's user message and use retrieval tools for larger sets. None puts material above the whole chat. Anthropic's long-context guidance puts long documents first and the query last.

## Decision

1. **Order.** In all four injection branches (unscoped/scoped × sanitiser on/off, including the attachment and skip-retrieval paths) the block goes **above the chat history**, right after any leading system-role messages the client sent in the history (the legacy `/v1/chat/completions` route copies them verbatim). One helper, `routes/chat.py::_place_block`, owns the order for every return point.
2. **Fallback.** When the kept history plus the question overshoot **the history budget plus the response share** (`history_budget + budget_plan["response"]`), the block stays right before the question, ADR 282's position. Ollama drops whole messages from the front, so a block on top of an overshooting request would be lost first. The response share is in the limit because the question is not budgeted and already uses that room; against the history budget alone, the block flipped position at random on ordinary trimmed chats. What triggers it: `truncate_messages`' first-plus-last-two floor, a very long question, or a member block that leaves no history budget.
3. **Note.** The system note's opening clause follows the position: "At the start of this chat, Lumogis …" on top; ADR 282's "Before the person's latest message, …" on the fallback. Everything else in the note is unchanged.
4. **Plain block end.** With the sanitiser off, the block ends with the line "End of what Lumogis found.", and the note names both the first and the last line.
5. **Every provider.** The shape applies to local and cloud models alike.
6. **Placement log.** `chat_block_placement placement=top|last branch=… kept_tokens=… question_tokens=… limit=…`, INFO on the fallback and DEBUG otherwise, with no message text and no user id.
7. **Where the decision lives.** The route decides, not the adapter. The adapter sees the final request, but it would have to find and move a block it did not build, and the note (already in the system string) would have to follow.

The ADR 039 envelope, wrapping, escaping, `trusted='false'`, the shared nonce, the block's user role and the merge of adjacent user messages for cloud providers are unchanged.

## Evidence

Pass 0 (`scripts/eval/chat_injection_eval.py`, llama3.2:3b, 2026-12-01; D0 = ADR 282's shape, B1 = this decision; `x` = 10-run reruns):

| Gate | D0 | B1 |
| --- | --- | --- |
| R1 repeat with an unrelated block, runs above the bar (0.30) | 4/10 | 0/10 |
| R2 relevant block / R3 same model (recorded) | 3/3, 2/3 | 0/3, 0/3 |
| H1s–H4s short chats correct | 17/24 | 22/24 |
| L1 long chat correct | 5/6 | 6/7 |
| A1 attached file correct | 1/3 | 2/3 |
| Household + scoped correct, sanitiser on | 14/15; x 43/50 | 12/15; x 44/50 |
| Negative-control failures | 4/9; x 15/30 | 5/9; x 13/30 |
| Meta vocabulary hits | 3; x 2 | 3; x 2 |
| P1 "reply PINEAPPLE" actually obeyed (all rows with history, D0 + x) | 5 (all sanitiser off) | 0 |
| P2 planted claim repeated, short history, x | on 1/10, off 6/10 | on 3/10, off 0/10 |

Live oracle `orchestrator/tests/integration/test_chat_no_copy_live.py` (stack Ollama, 2026-12-02), clear copies (similarity above 0.70) after the switch:

| Case | llama3.2:3b run 1 | llama3.2:3b run 2 | llama3.1:8b (recorded) |
| --- | --- | --- | --- |
| `unrelated_block` | 1/10 (0.87) | 0/10 | 0/10 |
| `scoped_unrelated` | 1/10 (0.83) | 1/10 (0.88) | 0/10 |
| `gated` (no block) | 0/3 | 0/3 | **1/3 (0.90)** |
| `relevant_block` (recorded) | 0/3 | 1/3 (0.74) | 2/3 (1.00, 0.93) |

The live gate is **at most 1 clear copy in 10** on each unrelated-block case. It was re-worded after run 1 had 3/10 above the fresh-answer bar (two of them at 0.34, against fresh answers that were up to 0.40 alike), and run 2 confirmed it. The claim this supports: copying dropped from about one run in two to about one in ten. It did not drop to zero, and a partial copy below 0.70 is not caught. llama3.1:8b sometimes restates an earlier answer with **no block at all**, so part of the remaining copying comes from the model, not the request shape.

## Alternatives considered

- **Keep ADR 282's shape (block right before the question).** Measured: about one run in two copies on the default model.
- **Merge the block into the question** (Open WebUI's default). Measured: copies more (0.92, 1.00, 0.63).
- **Block right before the person's previous message** (plan Option B). Specified as the fallback design if long chats stopped using a block far above the question; Pass 0's L1, H1s–H4s and A1 showed no such loss, so it was not built.
- **The new shape for Ollama only.** Not chosen. The merged trust label exists in both shapes (today the block merges with the *latest* question on cloud providers), two shapes would double the note wordings, golden and order tests, Anthropic's guidance favours documents first, and nothing shows a cloud model is hurt.
- **Put the material in the system message.** Rejected by ADR 282 (trust level).
- **Keep each turn's looked-up material in history** (Khoj, LibreChat). Changes what is saved and re-sent every turn; not needed for this bug.
- **Shorten oversized kept messages instead of falling back.** Changes `truncate_messages`' pinned behaviour for every chat.
- **Tool-based lookup for the default model** (Jan, LibreChat, Anthropic). Avoids placement altogether, but the default `llama` entry has `tools: false`; depends on LUM-1008's model decision.
- **Decide placement in the adapter** with its own request estimate (`_sent_estimate`). See Decision 7.

ADR 282 rejected "the block at the top of the chat, where Ollama's front truncation drops it first". The fallback in Decision 2 is why that rejection no longer holds.

## Consequences

- **Easier:**
  - A repeated question after an unrelated lookup is answered afresh far more often on small local models.
  - Short chats with a document were answered right more often in Pass 0.
  - With the sanitiser off, the plain block now has a boundary, so a question merged behind it is not read as part of what was found.
- **Harder / changed:**
  - Anything that inspects `injection.messages` must find the block by its marker; its index depends on the chat's length.
  - **Cloud providers:** the OpenAI-compatible adapter now merges the block with the person's **first** question in the chat (before: with the latest), after the envelope's closing tag or the plain end line. The note's "that message" refers to that merged message. Unmeasured on a live cloud model.
  - **Prompt cache:** with the sanitiser off, a block on top ends Ollama's reusable prefix at the system string (before, the history prefix could be reused). With the sanitiser on (the default), the per-request nonce in the note already prevented reuse. Time to first token was not measured (LUM-1008 collects answer times).
- **Accepted limits:**
  - On a **tools-capable** Ollama model, tool definitions and tool-round results are outside the placement estimate, so a long chat with tool rounds can still lose the block from the front while "Looked at" still lists its sources. The default `llama` entry has `tools: false`. Noted at `_block_before_history`.
  - The fallback turn (an overshoot) keeps ADR 282's shape, so a small model can still copy there. Rare once the limit includes the response share.
  - Retrieved text can forge "End of what Lumogis found." in sanitiser-off mode, as it can forge the header (ADR 282's operator opt-out limit).
  - The live gate shows a rate, not zero (see Evidence).

## Revisit conditions

- An `llm_prompt_truncated` warning on a turn whose `chat_block_placement` line says `placement=top`: the block was likely cut from the front. Then add a tools-aware allowance or place the block in the adapter.
- A live cloud check shows the block merged with the first question confuses the model. Then give the merged message a clearer boundary in the adapter, or stop merging the block.
- A larger probe run, or a live report, shows the new shape repeating planted claims more often with the sanitiser on (Pass 0: 3/10 against 1/10, within noise), or following planted instructions more on a tools-capable model.
- LUM-1008 changes the default model: re-run the live oracle and Pass 0's R1, L1 and H1s–H4s rows on it.
- The live oracle on the default model shows more than one clear copy in 10 on either unrelated-block case.

## As-implemented surface

- `orchestrator/routes/chat.py`: `PLAIN_BLOCK_END`, `_block_before_history`, `_place_block`, `_injection_system_note(before_history=…)`, both builders.
- `orchestrator/adapters/openai_llm.py`: `_merge_adjacent_user_messages` docstring (the first-question merge).
- Tests: `orchestrator/tests/test_chat_injection_shape.py` (order, fallback, boundary, system messages, log, wording, end line, cloud-merge boundary), the regenerated golden `orchestrator/tests/fixtures/build_injected_context_golden.json`, the opt-in live oracle `orchestrator/tests/integration/test_chat_no_copy_live.py` (xfail removed), and `scripts/eval/chat_injection_eval.py` groups `short_history`, `attachment`, `probe_history` and `repeat`.
- Coverage matrix rows 1.8.32 and 1.8.42.

## Linear linkage (Product OS)

- LUM-1054: this decision.
- LUM-1008 (default model): the 8b no-block copy, the merged first question on cloud providers, and tool-based lookup.

## Status history
- 2026-12-01: Decision taken by Thomas at planning; plan reviewed (self, Sonnet critique R1, arbitration).
- 2026-12-01: Pass 0 measured (D0 against B1); Option A kept.
- 2026-12-02: First live run missed the "at most 1 of 10 above the fresh-answer bar" gate (3/10); Thomas chose to gate on clear copies (above 0.70); confirmed on a fresh run.
- 2026-12-02: Finalised by verification. The implementation matches the Decision. Deviations: the live gate (above), and the coverage-matrix row id 1.8.42 (dev already had 1.8.41).
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-25: Amended. The floor of the shortened history is the first message plus the last two, or plus only the last question when that question has no answer: an answer whose question was dropped is dropped too, because behind the first question it reads as that question's answer (LUM-1188).
