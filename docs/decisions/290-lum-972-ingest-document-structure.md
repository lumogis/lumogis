# ADR-290: Keep document structure on ingest — element list, embedder tokenizer from Ollama, ingest version
**Status:** Finalised (chunker loss rules and pipeline version amended by [ADR 317](317-lum-1052-chunker-lost-text.md))
**Created:** 2026-11-24
**Last updated:** 2026-11-24 (finalised by verification)
**Decided by:** claude-opus-5-5 (exploration (LUM-972)); finalised by verification
**Linear:** LUM-972
**Builds on:** ADR 277 (the outbound contacts of a default install)

## Context

Ingest silently loses structure: Word tables are dropped (`docx_extractor.py` read `doc.paragraphs` only), PDFs are OCR'd only when the whole file has under 50 characters, no chunk knows its page, and `chunk_text` flattens lists and tables while counting tokens with tiktoken `cl100k_base` rather than the embedder's tokenizer. The extractor contract `fn(path) -> str` is shared by file ingest and email attachments; the embedder runs inside Ollama, so its tokenizer is not in Python; Rescan skips files whose hash is unchanged, so a better pipeline would never reach existing libraries. Constraints: no new dependency, no new outbound contact (ADR 277 already documents the one STT adds), offline installs, AGPL core.

## Decision

Extractors may return a Lumogis-owned `list[DocElement]` (heading, paragraph, list item, table; with page and heading level), or an `ExtractResult` that also reports OCR page counts, as well as `str`. One helper (`services/document_elements.py`, `extract_elements`) turns any of them into elements, and a structure-aware chunker (`services/chunking.py`) packs them under a heading stack, never splitting a table row or list item. It merges small neighbouring sections and embeds `heading path + text` while storing and showing `text` only. The joined path is embedding-only, but each heading's own line stays in the stored `text` of the first chunk after it, so keyword (BM25) search on headings keeps working as with the old flat chunks.

Tokens are counted with a WordPiece tokenizer built from the local Ollama model's own vocabulary (`/api/show` verbose, `tokenizer.ggml.*`, through the already-installed `tokenizers` library). It is exposed as an optional `token_counter()` on the embedder, found with `getattr` and not part of the `Embedder` Protocol. llama.cpp stores the vocabulary in phantom-space form (`▁word` word starts, bare continuations, no `##`), so it is converted to WordPiece form first. The converted tokenizer matches Ollama's `prompt_eval_count` exactly on English, German, Swedish, numeric, CJK and emoji probes; the unconverted one under-counts by up to 2×. When the counter cannot be built (non-BERT model, unknown vocabulary shape, Ollama unreachable, `tokenizers` missing), the chunker falls back to cl100k × 1.25. The counter is part of the ingest pipeline: changing it needs an `ingest_version` bump. The tokenizer follows `EMBEDDING_MODEL`.

Chunks carry `page_start`/`page_end`/`heading_path` through the Qdrant payload, shared projections, citation DTOs, saved refs and Lumogis Web. Headings are sanitised with `sanitise_at_ingest` before they enter the embedding input or the payload. `file_index.ingest_version` (migration 090) lets an admin Rescan (`POST /ingest`) re-read documents indexed by an older pipeline, through an explicit `reread_older` flag that only the Rescan route sets. The start-up scan shares Rescan's code path but never re-reads for a pipeline change. Uploaded documents are re-read one at a time with **Read again**.

Operational contracts that come with it:

- A re-read writes the new points first and prunes stale ones after the last upsert, so a failed read never leaves a document less searchable than before. The prune uses a `must_not` clause, and a filter with an empty `must` is refused, so it can never match everything.
- A Rescan never moves (quarantines) a library-folder file; quarantine stays for the inbox sources.
- A re-reading Rescan runs in resumable 300 s slices (a cursor in the job payload), so the single batch worker stays available. The folder throttle applies only to files that are actually read.
- A Rescan re-mirrors the shared copies of each file it re-reads.
- A read that skipped OCR pages (page cap, time budget, a failed page) is written below the current version, so the next Rescan tries it again.
- PDF text is read with pdfminer `all_texts=True` (Form XObject text kept), page by page. Only pages with an image and little text are OCR'd, one page in memory at a time, and OCR adds to a page's text layer instead of replacing it.

## Alternatives Considered

- **Markdown + form-feed string contract:** smallest change, but page numbers and table rows would be inferred from text the document controls. Kept only as the fallback parser for `str` extractors.
- **docling-core `HybridChunker`:** a new dependency plus a Hugging Face tokenizer download. The algorithm is ported instead.
- **Docling extractor:** pulls in torch and model downloads. It stays an optional "Later" item, and the element list is its mapping target.
- **Unstructured:** brings spaCy runtime downloads, a cloud client and telemetry.
- **Vendored `bert-base-uncased` vocab:** silently wrong when `EMBEDDING_MODEL` changes.
- **HF `AutoTokenizer` download:** a new outbound contact that also breaks offline installs.
- **Counting by embedding (`prompt_eval_count`):** embeds in order to count. Used only as a live test oracle.
- **Automatic re-ingest after upgrade:** an unasked-for full-library re-embed and re-OCR on household hardware. A plain version check would have done exactly that, because the start-up scan uses Rescan's code path; hence the explicit flag.

## Consequences

- Easier: tables, list shape and scanned pages are searchable; citations say "p. 3"; later Docling, `.msg` or bounding-box work maps onto `DocElement`; the tokenizer follows `EMBEDDING_MODEL` with no network.
- Harder: three extractor return shapes (one helper owns the difference); every new payload consumer must copy the page fields (projection allowlist, DTOs) and treat `heading_path` / `section_header` as untrusted document text.
- Chunk boundaries change for every document. Chunk-level hashing (LUM-367) must hash the elements or record the counter identity, because the chunk output depends on which counter a job resolved. A library folder is re-read by one admin Rescan after upgrading; uploaded documents by **Read again**; paperless documents and email attachments only on their next change. Until then v1 and v2 chunks rank together, unmeasured.
- English chunks hold about 20 % less text (512 WordPiece ≈ 420 cl100k tokens), and vector count grows by about the same factor; recall impact unmeasured until the LUM-532 before/after.
- An email attachment is OCR'd for about a minute at most and keeps that first, possibly partial, verdict.
- PDF tables remain paragraphs in this version.
- OCR speed on arm64 is unmeasured (Pass 0 measured amd64 only), and the release smoke (`scripts/release/smoke/`) uploads plain text, so it does not exercise per-page OCR on either architecture. The per-file OCR budget bounds slow hardware: pages past it are skipped, and a library file is retried by the next Rescan.

## Implementation notes (verification 2026-11-24)

- A document whose only content is headings becomes one chunk of its heading lines (the plan said trailing headings are dropped). Deliberate: a one-line Word title must not empty the old index of that file.
- A re-read that skipped OCR pages does not replace an index the document already has when the file is unchanged, or when the partial read gave no chunks (`ingest_partial_ocr_kept_old_index`; `test_partial_ocr_never_replaces_a_complete_old_index`). The row stays as it was, so a later Rescan tries again. A new or changed file with some readable pages is still indexed and stored as version 1, as planned.
- The embedding input always carries the full sanitised heading path. For an extreme path (6 headings of 200 characters) the chunker may have sized the chunk against a shortened prefix, so that one input can run past 512 tokens. It still fits the embedder's context window. Noted at the call site in `_ingest_chunked_text`.
- A file whose read returns no result (transient failure, unstable or oversized file) keeps the folder throttle on, as a read file does. Slightly more conservative than the plan's "throttle only after a read".
- Verification fixed two chunker budget edges: a sentence that fitted later pieces but not the first one under pending heading lines was emitted whole over budget (now cut into words), and the cost of merged sibling sections is now counted on the joined text. The golden chunk output did not change, so `INGEST_VERSION` stays 2.
- Measured on the test computer (AMD Ryzen 9 5900X VM, 6 vCPU, Ollama 0.40.14, `nomic-embed-text`): OCR 0.57 s/page at 200 DPI, +17 MB peak memory; a 32-text embed batch 0.21 s. Documents per hour during a re-read are set by the 10-files-a-minute throttle (about 600), not by OCR or embedding.

## Revisit conditions

- Ollama adds a tokenize endpoint, or stops exposing `tokenizer.ggml.tokens` in `/api/show` verbose → switch the counter source.
- The default `EMBEDDING_MODEL` becomes a non-BERT tokenizer (`tokenizer.ggml.model` ≠ `bert`) → add a BPE/SentencePiece builder from the same metadata, or accept the cl100k fallback with measurement.
- A Docling-class extractor ships (full image or sidecar) → it emits `DocElement`s with bbox; revisit PDF tables.
- LUM-532's before/after shows the new chunk size hurts recall → retune `max_tokens` / merge thresholds.

## Status history
- 2026-11-24: Draft created in exploration (headless, LUM-972)
- 2026-11-24: Revised during plan review (round 1) — heading lines kept once in the stored chunk text (critique R1 D1#3: removing them would have regressed keyword search on headings for every text source); the path prefix stays embedding-only.
- 2026-11-24: Revised during plan review (round 2) — the vocabulary is converted from llama.cpp's phantom-space form before WordPiece (critique R2 D1#2, measured live: the literal vocabulary under-counted by up to 2×); the operational contracts (upsert-then-prune, no quarantine for library files, resumable re-read slices, partial OCR re-read, Form XObject text, OCR merge) are recorded in the Decision.
- 2026-11-24: Finalised by verification — implementation confirmed the decision. Corrected `EMBEDDER_MODEL` → `EMBEDDING_MODEL`; recorded that the start-up scan never re-reads (explicit `reread_older` flag), that Rescan re-mirrors shared copies, and that headings are sanitised; implementation notes added.
- 2026-12-07: **Amended by [ADR 317](317-lum-1052-chunker-lost-text.md)** (LUM-1052). The chunker never drops source text: a heading with nothing after it is now written (as a section of its own), heading lines over the six-line or half-budget cap become a leading paragraph, a wide or split table header is written as a plain line, the stored heading line keeps every word, and `INGEST_VERSION` is 3. The version list moves to `services/ingest.py`; migration 090 is unchanged.
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-25: **Amended by [ADR 424](424-lum-1189-inbox-misses-nothing.md)** (LUM-1189). Every library scan runs in slices, not only a re-reading one.
