# ADR-280: Chat looks up the household's documents by default and names them
**Status:** Finalised
**Created:** 2026-11-20
**Last updated:** 2026-11-20
**Decided by:** as-shipped implementation (retrospective), with Thomas (2026-11-20)
**Finalised by:** /record-retro 2026-11-20
**Plan:** none. Shipped in 0.14.1 before a formal plan / verify cycle for this chunk
**Exploration:** `.cursor/explorations/chat_auto_rag_default_on_retro.md`
**Draft mirror:** `.cursor/adrs/chat_auto_rag_default_on.md`
**Supersedes:** ADR 059 decision 6 ("`LUMOGIS_AUTO_RAG_ENABLED` defaults `false`"). The rest of ADR 059 stands.

## Context

ADR 059 added document auto-RAG to chat and made it opt-in. On a Release install that left Chat unable to read the library:
- the default local model (`llama`, `llama3.2:3b`) has `tools: false`, so it never calls `search_files`;
- `LUMOGIS_AUTO_RAG_ENABLED` was off, and the Release `example.env` does not mention it.

On a fresh 0.14.0 install with five household PDFs, "When does the boiler warranty run out?" got "I don't have access to real-time information…" although search found the invoice. Only scoped document chat (ADR 101) used documents. It surfaced while taking screenshots for the website, whose main promise is answers from your own files.

## Decision

Core looks up relevant document passages before every unscoped chat turn **by default**, and the answer **names the files it looked at**.

- `config.get_auto_rag_enabled()` defaults to `True`. It is a code default, so installs updating from 0.13 or 0.14.0 get it without a new `.env` line. `LUMOGIS_AUTO_RAG_ENABLED=false` turns it off.
- Unscoped `build_injected_context` returns a `DocumentCitation` for each document fragment it injected, trimmed together with the fragments. `POST /api/v1/chat/completions` then returns `lumogis.context_citations` for unscoped chat too, on the first streamed chunk or in the JSON body. It is the same contract as document chat; there is no new route or field.
- Lumogis Web shows the files under a completed answer as **"Looked at:"**, once each, best match first, without the upload id prefix.
- The label is "Looked at", not "Sources". The list is what the model was given, not proof that each file was used. Without a reranker, the file that holds the answer can rank below others.

## As-implemented surface

- `orchestrator/config.py`: `get_auto_rag_enabled` (default `True`).
- `orchestrator/routes/chat.py`: `build_injected_context` builds `doc_hits_used` → `doc_citations`.
- `orchestrator/routes/api_v1/chat.py`: `_resolve_scoped_injection`, unscoped branch.
- `clients/lumogis-web/src/features/chat/ChatPage.tsx` (`onContextCitations`, `MessageBubble`), `threadStore.ts` (`ChatMessage.sources`, `FINISH_ASSISTANT.sources`) and `sourceNames.ts`.

## Alternatives considered

- **Turn it on in the Release `example.env` only.** Not chosen: existing installs keep their `.env`, so updating households would stay broken.
- **Give the local model tools.** Not chosen: small local models skip or misuse tool calls, which is why ADR 059 exists.
- **Label the list "Sources" and drop low-scoring files.** Not chosen: on the car-insurance question the right file ranked third (0.583 after 0.750 and 0.700), so a cut-off would hide the answer's real source.

## Consequences

- **Easier:** a default install answers from its documents with the local model, and users can check an answer against the named files. Scoped and unscoped chat share one citation contract.
- **Harder:** every unscoped chat turn embeds the question and searches Qdrant. The extra latency is small but not measured. Tests that assume auto-RAG off must say so; the two-user isolation tool-path test pins it off.
- **Privacy:** with a cloud model, the looked-up passages go to that provider with the question. This is the same class as `search_files` (ADR 059, *Operator trade-off*). Privacy mode still blocks cloud models for the household.
- **Must hold:** auto-RAG sees only what the asking member may see (personal-mine + shared + system). `test_auto_rag_injects_only_the_callers_documents` pins this for two users.

## Revisit conditions

- A reranker ships on Release installs, or answers can be attributed to passages. Then consider "Sources" and listing only files the answer used.
- Measured auto-RAG latency exceeds about 1 s per turn on the reference hardware.
- The injected message shape changes (LUM-1006). Check that the citations still match what was injected.

## Testing retrospective

- **Added:**
  - unscoped citations in `test_document_chat_injection.py` (sanitiser on/off; none without documents);
  - `test_api_v1_chat.py::test_unscoped_chat_returns_its_sources`;
  - `test_two_user_isolation.py::test_auto_rag_injects_only_the_callers_documents`;
  - `sourceNames.test.ts`;
  - two `ChatPage.test.tsx` cases.

  Each new test fails against the old code.
- **Run:**
  - full backend unit suite: one assumption failure, fixed by pinning; isolation file 8/8;
  - web chat Vitest 99 passed;
  - `tsc`, eslint and ruff clean.
- **Live:** on a 0.14.0 Release install with the change, boiler, roof and term-date questions were answered correctly with the right file first. The car-insurance question was answered wrongly because of ranking (LUM-1006).
- **Gaps:** no live Playwright check of the "Looked at" line; latency not measured; the release smoke does not assert citations.

## Linear linkage (Product OS)

- **Existing issue:** LUM-308 (auto-RAG; Done). This ADR changes its default.
- **New issue needed:** no. Ranking quality is folded into LUM-1006.
- **Historical evidence only:** no. Shipped in Lumogis 0.14.1.

## Status history

- 2026-11-20: Finalised by /record-retro (retrospective).
- 2026-11-23: Revisit condition "the injected message shape changes" checked by /verify-plan for LUM-1006 ([ADR 282](282-lum-1006-chat-context-injection-shape.md)): citations still match what was injected (`test_cited_files_are_in_the_block`, all four branches). No change to this decision.
