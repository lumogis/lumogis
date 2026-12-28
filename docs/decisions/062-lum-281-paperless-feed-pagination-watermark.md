# ADR 062: LUM-281 — paperless feed pagination watermark (as-shipped)

**Status:** Finalised
**Created:** 2026-05-23
**Last updated:** 2026-12-24
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-05-23 (Composer)
**Plan:** none — shipped via Cursor agent branch before formal plan / verify for this slice
**Linear:** LUM-281

## Context

**LUM-281** v0.1 ingest (**ADR 054**) polls paperless-ngx with **`added__gt=<since_cursor>`** over paginated **`/api/documents/`** results. The initial implementation advanced the in-memory **`since_cursor`** passed to **`fetch_documents_page`** after each ingested row when **`ingest_external_document`** signalled **`advance_external_poll_cursor`**. Because **`added__gt` is strict**, page *N+1* could omit every document sharing the same **`added`** timestamp as rows on earlier pages — a silent skip typical after bulk imports. Fix landed on **`dev`** via **`cursor/critical-correctness-bugs-6eb7`** (commit **`d2b323cf2`**, merge **`59476cd31`**) without a Product OS plan/verify loop.

## Decision

In **`orchestrator/signals/feed_monitor.py::_poll_paperless_source`**:

1. Capture **`fetch_since = cursor`** once per poll tick (from **`_fetch_poll_cursor`** at tick start).
2. Pass **`since_cursor=fetch_since`** to every **`PaperlessPoller.fetch_documents_page`** call in that tick.
3. **Do not** update in-memory **`source.poll_cursor`** between pages based on per-document ingest results; **`ingest_external_document`** continues to persist **`sources.poll_cursor`** in Postgres per document.

Add regression test **`orchestrator/tests/test_paperless_feed_pagination.py::test_paperless_poll_freezes_since_cursor_across_pages`**.

### Amendment 2026-12-24: when a poll ends

`fetch_since` still stays the same for the whole poll. New is what ends the walk:

1. **Only paperless's `next` link says whether there are more pages.** Until now a page that gave no documents ended the walk. Documents without text are left out before that check, so a full page of them ended every poll at the same place, and nothing after it was ever taken in.
2. **A page whose `count` is smaller than on the page before ends the poll before anything from it is taken in.** Pages are cut by position. After a deletion in paperless, documents move back to a page that was already read, and taking in a later one would move the stored cursor past them. The next poll starts again from the stored cursor.
3. **The chunk cap only ends a poll that has already taken something in.** A single document above the cap ended every poll before it.

The stop on a blocked document (ADR 067) is unchanged.

Known limits: if a poll ends between two documents with exactly the same `added`, the strict filter leaves out the second one. New documents that arrive between two page requests can hide a deletion from the `count` check.

## Alternatives considered

- **Advance watermark between pages** (pre-fix behaviour) — rejected; breaks strict **`added__gt`** pagination when timestamps collide.
- **Switch to webhook-only ingest for bulk libraries** — out of scope for v0.1 (**ADR 054**); polling remains default.

## Consequences

**Positive:** Multi-page poll ticks ingest all pages for a shared **`added`** timestamp batch; aligns runtime behaviour with **ADR 054** incremental poll intent.

**Limits:** Unit-level mock test only; scheduler per-tick caps unchanged.

## Revisit conditions

- paperless API filter/ordering semantics change — revisit watermark strategy with **ADR 054**.
- Missing-document reports after bulk import — add compose integration against live paperless-ngx.
- Pagination refactor in **`feed_monitor`** — preserve **`fetch_since`** invariant and keep regression test green.

## Linear linkage (Product OS)

- **LUM-281:** parent ingest programme — this fix is post-ship correctness under that umbrella (comment via tracker update, not a new issue required).
- **New issue needed:** no

## Testing retrospective

**`.verify-venv/bin/python -m pytest orchestrator/tests/test_paperless_feed_pagination.py -q`** — **1 passed** on merged **`dev`**. Full **`make test`** not re-run for this retro slice.

## Status history

- **2026-05-23:** Finalised by retrospective — product merge **`59476cd31`** on **`dev`**.
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-24: Amended (LUM-752): what ends a poll. Tests: `orchestrator/tests/test_paperless_feed_pagination.py`, and against a live paperless-ngx in `orchestrator/tests/integration/test_paperless_live_pipeline.py`.
