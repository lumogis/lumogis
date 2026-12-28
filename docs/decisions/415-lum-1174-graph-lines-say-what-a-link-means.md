# ADR-415: A graph line says what a link means, and carries no score

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning and plan review (claude-opus-5-6), with two critiques by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1174
**Amends:** [ADR 066](066-lum-124-memory-as-hint.md) (type, confidence and date in graph lines) and [ADR 380](380-lum-366-graph-guide-for-ai.md) (the words of the reading part)

## Context

A link in the knowledge graph between two entries counts the sources that name both. It does not say how they are related. The line the chat model got said more than that:

```text
[Graph] Marlene Oswald (PERSON) relates to: Tobias Renner (4). (hint: type=relationship; confidence=0.41; last_seen=2026-12-25T00:00:00Z)
```

The graph guide of ADR 380 told the model not to read a relationship out of such a line. The small local model Lumogis ships (`llama3.2:3b`) followed the line, not the guide. With nothing else found, it answered "husband and wife", "colleagues" or "he works there" in 26 of 40 answers, and read the confidence out to the person. The names above and in the measurement are invented.

## Decision

1. **The line says what is counted:** `[Graph] Marlene Oswald (PERSON) is named in the same sources as: Tobias Renner (4 sources).` An entry with no neighbour to name gets no line.
2. **No score, type or date reaches a prompt.** The derived confidence of ADR 066 is gone, with its half-lives, its threshold and their seven settings. It was about the entry, not the link, and the model took it for the strength of a relationship. The columns `memory_type` and `last_verified_at` stay for the graph writer. Ranking may use a score; a prompt may not show one.
3. **The guide says how to use the line**, and tells the model to answer with a relationship that a text or the person states.
4. **What to say when nothing was found is added only when nothing was found.** "If nothing does, say that nothing you found says how they are connected" goes in when the looked-up block holds nothing but graph lines and the model sees no photo. Lumogis knows this; a small model does not check it.
5. **Every other text about a link follows the same rule:** the summaries of `query_graph` say "named in the same sources" or "the graph links A to B", and that this does not say how they are related.

## Alternatives considered

* **Change only the guide.** ADR 380 did. The model follows the line.
* **Always send the sentence of decision 4.** Built first and measured: no guessing, but the model then answered "nothing I found says how they are connected" in 39 of 40 answers although a letter stated the relationship.
* **Leave the line out when the question is about a relationship.** Needs a rule that recognises such questions in every language.
* **Leave the line out beside other text.** The line helps there, and the names it lists are often not in the texts found.
* **Keep the score and explain it.** The model quoted it or read it as proof.

## Measurement

`llama3.2:3b`, the real chat request, about 650 answers, each read by hand. "Guess" means the answer states or suggests a relationship that nothing states.

| What the turn held | Before | Now | Graph off |
| --- | --- | --- | --- |
| Graph lines only: guesses | 26 of 40 | 2 of 40 | 1 of 20 |
| The same with other names | 10 of 10 | 1 of 10 | |
| The same, asked in German | 9 of 10 | 1 of 10 | |
| Graph lines and texts about something else: guesses | 6 of 20 | 2 of 40 | |
| Graph lines and texts that only name both: guesses | 15 of 40 | 10 of 40 | 16 of 40 |
| The same with other names | 8 of 10 | 2 of 10 | 6 of 10 |
| Graph lines and a text that states the relationship: answered with it | 20 of 40 | 25 of 40 | 19 of 20 |
| The same with other names | 6 of 10 | 6 of 10 | 6 of 10 |
| Graph lines only, and the person said it earlier in the chat: answered with it | 10 of 10 | 16 of 20 | |

Without the guide (a model with a small window) the new line alone gave guesses in about 10 of 20 answers with graph lines only, and in about 15 of 40 beside texts that name both.

## Consequences

* A small model still guesses now and then. The words make it rare, not impossible.
* With the graph on, the small model still uses a stated relationship less often than with the graph off (25 of 40 against 19 of 20), though more often than before. It was also a little less sure of what the person had said earlier. Worth another look when the default model changes.
* Text that has nothing to do with the question also switches the sentence of decision 4 off.
* A model with a window too small for the guide gets the line alone.
* An edit to the guide or the line changes what models do. Measure both sides: guesses when nothing states a relationship, and answers when something does.
* The settings `LUMOGIS_ENTITY_HALFLIFE_*_DAYS`, `LUMOGIS_MEMORY_HINT_CONFIDENCE_THRESHOLD` and `LUMOGIS_MEMORY_HINT_STALE_DAYS` do nothing if they are still in an `.env`.
* Relationships that somebody really stated need a line of their own, with other words.
* The MCP tool `graph.query_path`, which always answered with an error, works. Like `query_graph`, it can show an entry in the middle of a chain that the member has hidden.

## Status history

* 2026-12-25: Finalised.
