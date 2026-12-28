# ADR-426: Every search point names the model behaviour that made it, and Lumogis renews the others in place

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** Thomas (the update and one renewal before the release); design by planning and plan review (claude-opus-5-6), with a review by a second model (Claude Sonnet)
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1186 (and the Ollama part of LUM-1085)

## Context

Vectors from two embedding models, or from one model run by two Ollama versions that split words differently, can't be compared. Ollama 0.20.3, which Lumogis shipped, gives `nomic-embed-text` other vectors than 0.30.0 to 0.40.25 for words with capitals or umlauts (cosine 0.38 to 0.49 for ordinary German sentences, 1.0 for lower-case English), and finds less. In a small invented test with 25 items and 14 questions, the right item came first 3 times with 0.20.3, 2 times when the old index was asked with 0.40.25, and 13 times after the renewal.

An index holds documents, mail attachments, chats, notes, saved pages, voice memos, entries, feed and mail signals and memories. Content that was deleted or un-shared must not return, and an update that failed must still go back.

## Decision

1. Each point carries `embed_space`, the id of the vector space that made its vector. The Qdrant adapter writes it, and document ingest, which embeds long before it writes, records the space it started in. A point without it, or with another id, is out of date.
2. A vector space is recognised by behaviour, not by name or version: three fixed sentences are embedded and compared with the stored ones (`app_settings`). Same within cosine 0.98: same space. So GPU or CPU, or an Ollama update that changes nothing, causes no renewal.
3. A background worker renews out-of-date points **in place**: it computes the text from the point (documents, conversations, entries) or its Postgres row (memories, signals) and updates the vector, which Qdrant refuses for a point that no longer exists. It never inserts a point, so nothing deleted or un-shared can come back. If the space changed while a batch was embedded, it writes nothing and ends the pass.
4. A renewed vector gets the current id only after the worker has read the text again and found it unchanged. In between it carries the value `renewing`, so a stop in the middle, or somebody saving at that moment, leaves the point to the next pass.
5. The worker waits while an app update is unfinished. ADR 355 wants data changes at start-up to be migrations, because going back restores data only after a migration; this one starts only when the update has passed, so nothing can go back by itself any more. It keeps no progress of its own: what is left is what carries another id.
6. One point that can't be renewed is set aside until the next restart and counted in Health. It does not stop the others.
7. A model with another vector size is reported in Health and at start-up, not converted.
8. The bundled Ollama runs with `OLLAMA_NO_CLOUD=1`. The new version otherwise contacts `ollama.com` by itself at start and at intervals. `OLLAMA_NO_CLOUD=0` in `.env` allows it and Ollama's online models.
9. The admin `/restore` leaves out chat, note, saved page and voice memo points whose item is not in the database. It used to write them with an empty vector, so they were not found by meaning; the renewal would make them findable although they may have been deleted since the backup.
10. The bundled Ollama keeps at most 1024 MiB of earlier chats' state for each chat model (`LLAMA_ARG_CACHE_RAM`; `.env` changes it). Ollama 0.40 keeps that state in normal memory, by default up to 8192 MiB, also when the model is on a graphics card. Measured on 0.40.25: with the limit it stayed at 987 MiB, without it 1976 MiB after four long chats and rising; going back to an earlier chat of 1,500 tokens took 0.4 s with the state kept and about 5 s without; a chat whose state is larger than the limit is not kept at all. 1024, because Core plans prompts up to 6,144 tokens at the default context, about 670 MiB for `llama3.2:3b` and 860 MiB for `qwen3:8b`, so one chat with a full prompt fits (for Gemma 4 12B see point 11); with `qwen3:8b`, a chat that a long answer takes past about 7,300 tokens is not kept.
11. The bundled Ollama keeps at most 4 checkpoints of a chat (`LLAMA_ARG_CTX_CHECKPOINTS`; `.env` changes it). For models such as Gemma, Ollama 0.40 saves them for the open chat in normal memory, also when the model is on a graphics card, about two with every question and up to 32 by default; the limit of point 10 does not cover those of the open chat. `llama3.2` and `qwen3` have none. Measured on 0.40.25 with `gemma4:12b-it-qat` on a graphics card: 170 MiB each; one stored chat of about 4,600 tokens took 720 MiB, 510 of it three checkpoints. So 32 would be about 5.4 GB and 4 about 680 MiB (worked out). Measured with `gemma3:1b` on the processor, one chat of many short questions: all 32 were in use after about 16 questions; with 3, 4, 6 and 32, the next question, going back to the chat after another one and asking for the same answer again took the same time (about 1 to 3 s). Changing the last question at about 3,000 tokens took 2 s with 4 and 15 s with 3; changing a question three back took 16 s with 4 and 2 s with 32. 4, because it is the smallest number that keeps changing the last question fast, and a stored Gemma 4 12B chat of 6,144 tokens (about 960 MiB, worked out) still fits into the 1024 MiB.

## Alternatives considered

- **Read every source again** (files, mail, chats): slow, several sources are gone or can't be read again, and each path would need its own guard against bringing deleted things back.
- **A second set of collections, then switch:** double the space, and every delete and un-share during the hours it takes would have to be applied twice.
- **A migration or one-off flag:** misses an Ollama the household updates itself, a rollback followed by another update, and an older backup that is restored.
- **Ollama version or model digest as the id:** renews everything after each harmless update.

## Consequences

- One renewal after this update, hours on a large library without a graphics card. Search works meanwhile and finds a mixture.
- Also repairs points an account import or `/restore` stored without a usable vector: both empty the mark, because the payload they read carries one that is no longer true.
- After `make rollback` the renewed points don't fit the old Ollama until the backup is restored or Lumogis is updated again; keyword search on documents is unaffected.
- A new writer needs nothing, unless it copies a vector (then it copies `embed_space` too) or embeds long before it writes (then it records the space it started in). A new kind of point must add its text to the renewal.
- Checked with `llama3.2:3b` on 0.40.25: tool calls, `json_schema` answers (ADR 354), token counts, the context size and streamed thinking (`qwen3:0.6b`) work as before. New: Ollama now writes the keys of a constrained answer in alphabetical order. Lumogis reads them by name, so nothing changes; a later schema can't rely on the order, for example a reason before a verdict.
- The admin backup holds chats but not notes, saved pages or voice memos, so on fresh volumes `/restore` brings back none of their points. The documented backup (ADR 098) restores everything and is the one to use.
- A few windows of milliseconds stay open in which somebody saves at the exact moment between the last look at a text and its mark. Closing them needs a lock on every writer.

## Revisit

If a different embedding model with another size is wanted: build new collections from the same text functions.

## Status history
- 2026-12-25: Draft
- 2026-12-25: Revised in plan review: the relation to ADR 355, and the empty mark for import and restore
- 2026-12-25: Finalised by verification. Added after the code reviews: the value `renewing`, setting single points aside, no contact with `ollama.com`, and `/restore` leaving out items that are gone
- 2026-12-25: Amended after a second plan review and the model test
- 2026-12-25: Amended after the memory test with Gemma 4 12B
