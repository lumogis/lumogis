# ADR-363: Live paperless-ngx fixture for the connector lane (LUM-309) is test-only and uses a deterministic embedder

**Status:** Finalised
**Created:** 2026-07-29
**Last updated:** 2026-12-19
**Decided by:** exploration (LUM-309)
**Finalised by:** verification 2026-12-19 (claude-sonnet-5-5)
**Relates:** ADR 054 (paperless v0.1 ingest), ADR 062 (feed pagination watermark), ADR 067 (blocked-high poll stall), [ADR 194](194-lum-753-integration-test-taxonomy.md) (integration test taxonomy)

## Context

The paperless connector (LUM-281) is the template for every external-document connector to come. Every test replaced the whole adapter method (`fetch_documents_page`), so URL construction, token auth, `added__gt` / `ordering` / `page_size`, the DRF envelope and the 401 and 429/5xx branches were never exercised. The nearest "integration" test ran on an in-process fake metadata store and an in-memory vector store, so no part of the lane had run against a real backend. LUM-733 (deletion), LUM-725 (writing to paperless) and LUM-283 (correspondent and tag mapping) all depend on a real server to design against.

## Decision

Add a **test-only compose fixture** (paperless-ngx plus a redis broker, SQLite backend) and drive the real poll to ingest path against it behind `make compose-test-paperless`. The lane has two layers: the adapter against the live REST API, then the whole poll to ingest path into real Postgres and real Qdrant.

To keep the gate fast enough to be run, the pipeline lane injects a **deterministic embedder that lives in the test tree**, so the Qdrant assertion needs neither Ollama nor a model pull. An early draft put a `fake` embedder backend in production code; the autouse mock-store injection in the test conftest already forces the lane to inject stores directly, so `get_embedder()` is never consulted and the production mechanism would have defended a path the fixture does not take. **No production code is changed.**

The lane is selected by the `paperless_live` marker and by path-gated CI (`.github/workflows/paperless-integration.yml`, PRs to the release branch and a weekly schedule). The image is pinned by digest. Seeding goes through `POST /api/documents/post_document/` with `.txt` files and `PAPERLESS_OCR_MODE=skip_noarchive`; `PAPERLESS_POLL_PAGE_SIZE=1` with three documents exercises the pagination loop without seeding 26.

## Alternatives considered

* **Full stack including Ollama** — spends its runtime on the embedding step, already covered by the release-candidate lane; a gate too slow to run is the LUM-718 failure again.
* **Adapter-level only** — shipped as the first commit, but does not meet the ticket's ingest acceptance criteria alone.
* **OpenAPI schema-contract test** — cheap, but cannot catch a documented-and-broken filter; a separate follow-up (LUM-749).
* **Recorded cassettes** — a mock with better provenance that stales as silently.
* **testcontainers-python** — a second orchestration idiom in a repo with an established `make compose-test-*` convention.

## Consequences

**Easier.** LUM-733, LUM-725 and LUM-283 can design against a server that really paginates and shapes its fields. The `live_stores` plus deterministic-embedder fixture is not paperless-specific, so later connectors reuse it.

**Harder.**
* Two more pinned containers to patch, and a fixture that breaks when paperless changes.
* The pipeline lane depends on displacing an autouse fixture, so it asserts its own store types (`PostgresStore`, `QdrantStore`) at setup rather than trusting the arrangement.
* The gate proves plumbing, not retrieval quality. Vectors are deterministic and meaningless, so a search-based assertion in this lane would be invalid.
* DRF answers 404 past the last page. That reached the poller's retry ladder (about 31 s of sleeping and an ERROR on every productive tick); it was fixed separately (LUM-747).

**Future chunks must know.**
* Seeding is asynchronous; wait until `/api/documents/` settles. Paperless has no health endpoint, so readiness is a `python3`/`urllib` probe accepting 200 or 302.
* `added` is read-only on upload and `PATCH` returns 200 while silently ignoring it. Documents that share an `added` timestamp (the ADR 062 case) must be stamped in the database, and the test asserts its own precondition.
* Operator floor for paperless is 2.16.2 or later. The ticket's "2.16.1 for the `added__gt` fix" was incorrect: 2.16.1 fixed `created` filtering.
* ADR 194 later removed the `make test` deselection of `paperless_live`: the marker selects for the gate and the tests skip and are counted like other live tests.

## Revisit conditions

* Paperless ships a real health endpoint: replace the status-code probe.
* `get_embedder()` gains a fast second real backend: drop the deterministic embedder.
* The gate exceeds about 6 minutes: use a pre-seeded image or volume snapshot.
* A second connector needs a live fixture (LUM-177, LUM-557): factor out a shared harness.

## Status history

- 2026-07-29: Draft created by exploration.
- 2026-07-29: Revised in plan review: the production embedder backend moved into the test tree.
- 2026-07-30: Implemented (adapter lane, pipeline lane, CI and operator doc); 15 live tests passed.
- 2026-12-19: Finalised by verification. Implementation deviated only in how the equal-`added` precondition is stamped (database, not REST `PATCH`, see above).
