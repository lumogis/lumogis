# ADR-300: Without a reranker, a hybrid hit reaches chat only if its dense cosine clears the floor
**Status:** Finalised
**Created:** 2026-12-01
**Last updated:** 2026-12-01
**Decided by:** as-shipped implementation (retrospective), LUM-1044 focused session; reranker default to be confirmed by Thomas
**Finalised by:** /record-retro 2026-12-01 (claude-opus-5-5)
**Plan:** none. Fixed in one focused session without the plan / verify cycle
**Exploration:** `.cursor/explorations/lum_1044_hybrid_dense_gate_retro.md`
**Draft mirror:** `.cursor/adrs/lum_1044_hybrid_dense_gate.md`
**Linear:** [LUM-1044](https://linear.app/lumogis/issue/LUM-1044/every-chat-answer-looks-at-an-unrelated-document-when-no-reranker-is)
**Amends:** ADR 059 §2 ("`MIN_BI_ENCODER_SCORE` does not apply to RRF score space"). Touches ADR 280 (its reranker revisit condition) and ADR 282 (the injection note).

## Context

`RERANKER_BACKEND=none` is the default (`.env.example`, the dev stack). Without a reranker, `services/auto_rag.py` `_hits_without_rerank` applied the 0.55 bi-encoder floor only to dense-only rows. Hybrid rows (`score_space: "rrf"`) were kept up to `top_k_post`, on the assumption that the 0.40 dense prefetch threshold held them back (ADR 059 §2). It did not:

- the BM25 prefetch leg in `adapters/qdrant_store.py` has no threshold, so one shared word ranks a chunk;
- the RRF score is a rank, not a relevance: the top fused hit scores 0.5 whatever it matched.

On lumogis-dev, "hi", "how to make acid" and a story request each "looked at" the household insurance summary. On llama3.2:3b, a repeated question then came back as a near copy of the earlier Claude answer (LUM-1044).

## Decision

1. **Dense gate for fused hits (unscoped chat, no reranker).** When the hybrid search returns RRF rows and no reranker is set (or the reranker fails), `_dense_gate` runs the dense leg on its own: `vs.search` without `sparse_query`, `limit = top_k_pre * 4` (the hybrid prefetch depth), `threshold = LUMOGIS_AUTO_RAG_MIN_BI_ENCODER_SCORE` (0.55), the same visibility filter. A fused row is kept only if its id is in that result, that is if its own cosine reaches the floor. Order and the reported score stay the fused ones (`score_kind: rrf_gated`).
2. **Scoped document chat is not gated.** The person chose the document; a vague "summarise this" must still reach it.
3. **Injection note.** The household note now says "If it is about their latest message, use it to answer directly; if not, leave it aside", and every note adds "Answer in your own words; do not copy earlier replies in this chat." The separate greeting sentence was folded into "leave it aside" to stay inside the 10 % system slot at 4096.
4. **Reranker default stays `none`.** With the gate, no-reranker installs no longer inject off-topic documents (measured below). A reranker on by default waits for LUM-461's GGUF reranker, which avoids shipping sentence-transformers on Release installs. ADR 280's revisit condition stays open.

### Measured (2026-12-01, dev stack data, nomic-embed-text)

| Question | Best fused hit, dense cosine | Chunks injected on `dev` | With this change |
| -- | -- | -- | -- |
| hi | aquarium-trip 0.434 | 3 files looked at | none |
| tell me about jesus | (no fused hit) | none | none |
| how to make acid | household-insurance 0.311 | 2 | none |
| explicit short story | household-insurance 0.359 | 2 | none |
| what does my home insurance cover | household-insurance 0.694 | 2 | 2 (unchanged) |

Replay of the switched-model chat on llama3.2:3b (word similarity to the earlier answer, three runs; `tests/integration/test_chat_no_copy_live.py`):

| Request shape | Similarity |
| -- | -- |
| No block (what the gate now sends for this question) | 0.09, 0.14, 0.18 |
| Unrelated block between earlier answer and question, new note | 0.52, 0.96, 0.92 |
| Same block placed before the history | 0.10, 0.06, 0.22 |
| Same block merged into the question | 0.92, 1.00, 0.63 |

The note does not stop the copying; the block's place does. Moving the block reopens ADR 282's shape (LUM-1006) and needs its eval (`scripts/eval/chat_injection_eval.py`), so it is not in this change.

## Alternatives considered

- **A BM25 score floor.** Not chosen: Qdrant's fused query does not return per-leg scores, and BM25 scores are not normalised across queries.
- **Return the dense cosine from the adapter** (`dense_score` on each RRF row). Not chosen: it changes the `VectorStore` contract that community adapters implement. The second query works through the existing `search()`.
- **Dense-only search when no reranker is set.** Not chosen: it gives up RRF ordering among the relevant hits for no gain in gating.
- **Fetch vectors (`with_vectors`) and compute cosine locally.** Not chosen: larger responses, and the adapter contract does not return vectors.
- **Ship a reranker on by default now.** Not chosen: see decision 4.

## Consequences

- One more dense Qdrant query per unscoped chat turn on no-reranker installs, only when the hybrid search returned fused rows.
- A chunk that matches only on keywords (an invoice number, a rare name) with a low cosine no longer reaches chat without a reranker. The `search_files` tool and the Search page still find it.
- The 0.55 floor was set for nomic-embed-text. Another embedder may need its own `LUMOGIS_AUTO_RAG_MIN_BI_ENCODER_SCORE`.
- A relevant block placed between an earlier answer and a repeated question can still make a small model copy; tracked on LUM-1006.

## Revisit conditions

- A reranker ships on by default (LUM-461): the gate then only runs as the reranker-failure fallback.
- The default embedder changes.
- Someone reports that an exact-term question (invoice number, name) no longer finds its document in chat.
- ADR 282's block placement changes (LUM-1006): re-run `test_chat_no_copy_live.py` and lift its xfail.

## As-implemented surface

- `orchestrator/services/auto_rag.py`: `_dense_gate`, `_hits_without_rerank(..., dense_scores=)`.
- `orchestrator/routes/chat.py`: `_injection_system_note`.
- `orchestrator/config.py`: `get_auto_rag_min_bi_encoder_score` docstring (no new env var).
- Tests: `orchestrator/tests/test_auto_rag.py` (gate dropped / kept, nothing relevant → nothing injected, scoped ungated), `orchestrator/tests/fixtures/build_injected_context_golden.json` (note text), `orchestrator/tests/integration/test_chat_no_copy_live.py` (opt-in replay).

## Linear linkage (Product OS)

- **Existing issue:** LUM-1044.
- **New issue needed:** no. The block-placement follow-up is folded into LUM-1006.

## Status history

- 2026-12-01: Finalised by /record-retro (retrospective).
- 2026-12-02: The revisit condition "ADR 282's block placement changes" was met by [ADR 302](302-lum-1054-block-before-history.md) (LUM-1054): `test_chat_no_copy_live.py` was re-run on llama3.2:3b and llama3.1:8b and its xfail lifted.
