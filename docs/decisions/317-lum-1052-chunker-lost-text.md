# ADR-317: The structure-aware chunker indexes every word of a document (LUM-1052)

**Status:** Finalised
**Created:** 2026-12-07
**Last updated:** 2026-12-07
**Decided by:** claude-opus-5-5 (exploration (LUM-1052), planning, plan review)
**Finalised by:** verification 2026-12-07 (claude-opus-5-5)
**Linear:** LUM-1052
**Amends:** [ADR 290](290-lum-972-ingest-document-structure.md) (keep document structure on ingest): its rule that a heading with nothing after it is dropped (LUM-972 plan step 7), and its pipeline version 2

## Context

Since ADR 290 (0.15.0), `orchestrator/services/chunking.py::chunk_elements` chunks every document Core indexes. It set text aside under budget pressure and never wrote it, in seven places:

1. A table header wider than half the remaining budget: the rows became paragraphs and the header row was in no chunk.
2. An oversized row (or a row that fits alone but not with its header) was split as plain text without its header.
3. Heading lines left pending at the end of a document that has content (an empty "Appendix" or "Signatures"). LUM-972 plan step 7 chose this, with no reason given.
4. More than six consecutive pending heading lines: all but the last six were dropped.
5. Pending heading lines over half the budget: all but the last were dropped.
6. A heading longer than 200 characters: the stored line used the truncated path text, so the words past the cap were lost.
7. A converted or split row was rebuilt by splitting its rendered Markdown on `|`, so an escaped `\|` inside a cell made a fake cell boundary.

The old `chunk_text` indexed all of this text. A re-read prunes the old chunks, so the text dropped out of keyword (BM25) and semantic search. A property check over 2 × 2000 random documents found 10,556 element instances with a missing word.

## Decision

`chunk_elements` never drops source text. Text that does not fit its structured form becomes a plain paragraph unit and goes through the existing packing and oversized-split path:

- A wide table header becomes one plain `" | "`-joined line, inserted before the table's first row (case 1).
- An oversized row whose header would have been written (the first row, or any row while the header is repeated) is split together with its plain header line, as one stream (case 2).
- Heading lines with nothing after them at the end of a document become a section of their own, with the current heading path. This is the rule the heading-only document already had; the sibling merge may fold it into a small previous sibling (case 3).
- More than six pending heading lines, or pending heading lines over half the budget, become one leading paragraph of their section, **all** lines in reading order (cases 4 and 5). Budget precedence (repeated header, prefix depth) is still decided with the larger heads cost and is not reordered, so other documents keep their chunk boundaries.
- The stored heading line keeps the full collapsed heading text; `heading_path` entries stay truncated at 200 characters (case 6).
- Plain row and header text comes from the **source cells** through one helper, `_plain_cells` (whitespace collapsed, empty cells dropped, `|` not escaped), which replaces three copies, two of them regex re-parses of the rendered row (case 7). An all-empty header or row keeps its previous text, so that output is unchanged.

A property test (`test_all_words_survive_random_elements`, both test counters, 2000 seeds each) asserts that every word of every heading, paragraph, list item and table cell is a whole token of some `Chunk.text`, with the Markdown `\|` escape undone. `INGEST_VERSION` goes from 2 to 3, so one admin Rescan re-reads the library and recovers the lost text. The golden fixture gains a trailing heading. The version list now lives beside `INGEST_VERSION` in `services/ingest.py`, because migration 090 (which documents versions 1 and 2) is applied and is not edited; `test_ingest_version_migration.py` fails if a version is undocumented.

## Alternatives Considered

- **Replace the chunker with docling-core `HybridChunker`:** rewrites every chunk boundary to fix edge cases, and its `omit_header_on_overflow` option drops headers by design. ADR 290 took its ideas only.
- **Keep the drops and document them:** leaves search loss in place.
- **Append trailing headings to the last chunk:** gives the wrong `heading_path` and can push that chunk over budget.
- **Write only the overflow heading lines as a paragraph** (the exploration's prototype for case 4): stores them after the last six, out of reading order.
- **Do not bump `INGEST_VERSION`:** indexes from 0.15.0–0.16.1 keep the gaps until each file changes.
- **Edit migration 090 to document version 3:** an applied migration stays as shipped (`db_migrations.py` records a checksum per file).
- **Key-value row serialisation:** a retrieval-quality change to every table chunk, not a loss fix.

## Consequences

- Easier: "no source word may vanish" is a tested contract of the chunker. Searching for a table column name, an "Appendix" or a "Signatures" heading finds the document again.
- Harder: a document ending in a heading gets one small extra chunk unless it merges. Its embedding carries little meaning; it matters for keyword matches.
- The stored heading line is no longer bounded at 200 characters; only `heading_path` is (≤ 6 × 200). A payload consumer must not assume heading lines in `text` are short.
- Every library file is read once more on the next admin Rescan: resumable, about 600 documents an hour on the test computer. Uploads need **Read again**. Paperless, RSS and page sources (`ingest_external_document`) and email attachments (`ingest_email_attachment`) get the lossless output only when their content changes (bulk re-read stays in LUM-1029's Later section).
- An older Core (version 2) treats a row at 3 as current, so `make rollback` keeps documents read by the new chunker, which only hold more text. No SQL is needed.
- ADR 290's rule "a heading with no unit after it is dropped" and its heading-only exception become one rule: pending heading lines are always written.

## Revisit conditions

- The chunker gains a new budget fallback that sets text aside: it must pass the all-words property, or this decision is broken.
- Measured retrieval shows heading-only chunks crowd out real hits in top-k (for example in a LUM-532 harness run). Then consider attaching trailing headings to the previous chunk when the budget allows.
- A future table serialisation (key-value rows, LUM-1029 PDF tables) replaces the Markdown row form. Then the wide-header and oversized-row rules must be restated for it.

## Status history

- 2026-12-07: Draft created in exploration (headless), five loss paths.
- 2026-12-07: Extended at planning and plan review: cases 6 and 7, the order-preserving heading paragraph, the version list in `ingest.py` with migration 090 untouched.
- 2026-12-07: Finalised by verification — implementation confirmed the decision; no deviation.
- 2026-12-07: References reworded for the public tree (no change to the decision).
