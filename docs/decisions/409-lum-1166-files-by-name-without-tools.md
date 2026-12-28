# ADR-409: A file asked for by its name reaches a local model without tools

**Status:** Finalised
**Created:** 2026-12-24
**Last updated:** 2026-12-25
**Decided by:** exploration, planning and plan review (claude-opus-5-6), with critiques by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1166
**Extends:** ADR 408 (a chat reaches a named file only when asked)

## Context

Chat finds a document by its name through a tool that the model has to call (ADR 408). The local model Lumogis ships, `llama3.2:3b`, and every model pulled from Ollama run with `tools: false`. So "find my CV" failed on a default install.

Giving the small model tools is not the way out. With only the file tools offered, `llama3.2:3b` answered none of 12 ordinary questions normally any more; without tools it answered all 12.

## Decision

1. **Lumogis looks the file up itself, before the model answers**, and only when the question asks for a file. Word rules in English and German decide that (`services/asked_documents.py`): a sentence starts like a request ("find my…", "what does my… say", "summarise the…", "gib mir meinen…") and names something, or a file name is written out. No model is asked.
2. **Any other question is sent exactly as before**, with no lookup, no extra text and no extra time.
3. **Only for a model that runs on this computer without tools.** Models with tools keep `search_files`. For an online model the lookup never runs.
4. **A near name is not a match.** Matching is that of `services/document_names.py`, with the reader's visibility, then narrowed: another person, year or month brings nothing, and a written file name finds only that file. A wrong file is worse than none.
5. **At most two files**, the person's own first, then shared ones, then what arrived by e-mail. Their text takes at most 11 % of the model's window, never more than 900 tokens, and comes off the chat's history, as web results do.
6. **The text is treated like any passage from the Library**: scanned, wrapped, with its origin counted by the privacy router, and listed under "Looked at". The note to the model says that a file was found by its name but does not repeat the name, which may be a sender's words.

## Alternatives Considered

- Offer small models only the file tools: spoils ordinary chats, as measured above.
- Compare every question with every file name: adds text, and so waiting time, to ordinary chats.
- Ask the model first whether a file is meant: one more model call on every turn.

## Consequences

- "Find my CV" and "what does my lease say about pets" work on a default install.
- The word rules know a limited set of phrases. A request in other words, a follow-up such as "and what does it say about pets?", or another language works as before, without the lookup.
- A file named like an everyday thing can come along: "where are my keys" brings in `Keys.txt`.
- A chat keeps its answers. If a later question in the same chat goes online, an answer taken from a file is part of the history then, as it is for every Library passage.
- "Find my passport" may bring `Passport Ben.pdf` when that is the only passport the person can see. The model is given the file's name.

## Revisit conditions

- The default local model can use tools without spoiling ordinary chats.
- Members often ask in ways the rules miss, or in another language.

## Status history

- 2026-12-24: Decided in exploration; plan review limited it to local models and to fixed ways of asking, because looser rules also matched everyday questions
- 2026-12-25: Finalised by verification. Code review added the check on person, year and month, the order that puts own files before mailed ones, and the rule that text pasted after "summarise" is what is meant
