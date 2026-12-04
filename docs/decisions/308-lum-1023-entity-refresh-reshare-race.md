# ADR-308: An entry edit's refresh updates projections only, then re-checks after writing Qdrant
**Status:** Finalised
**Created:** 2026-12-03
**Last updated:** 2026-12-03
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1023); revised in /review-plan arbitration R1
**Finalised by:** /verify-plan --headless 2026-12-03 (claude-opus-5-5)
**Linear:** [LUM-1023](https://linear.app/lumogis/issue/LUM-1023/renaming-an-entry-can-share-it-with-the-household-again-right-after)
**Plan:** `.cursor/plans/LUM-1023-entity-refresh-reshare-race.plan.md`
**Exploration:** `.cursor/explorations/LUM-1023-entity_refresh_reshare_race.md`
**Draft mirror:** `.cursor/adrs/LUM-1023-entity_refresh_reshare_race.md`
**Builds on:** [ADR 272](272-lum-966-entity-delete-wont-learn.md) (readers re-confirm `entities` hits, LUM-966); [ADR 158](158-graph-aware-entity-sharing-lum586.md) (`project_entity`, `share_origin`)

## Context

After a rename, kind change, merge, undo or mention move commits, `orchestrator/services/entity_edit.py` refreshes the entry's household copies and its personal search point (`_refresh_shared_projections`, `_refresh_search_point`). The shared refresh called `projection.project_entity`, an `INSERT … ON CONFLICT DO UPDATE` that writes the Qdrant point first. A member who unshares the entry between the refresh's read and its write gets the projection **row** back without consent; Postgres reads, the KG API and the graph reconcile treat that row as household-visible (LUM-1023, `risk:privacy`). The Qdrant point comes back too, but an orphan point exposes nothing today: every reader of the `entities` collection re-confirms the hit against Postgres under the visibility and hide rules (`services/tools.py`, LUM-966; `services/lumogis-graph/graph/query.py` `_fetch_entity_row_for_context`; dedup on live rows). The personal refresh can likewise upsert a point for an entry deleted in that window; readers ignore it, so that half is index hygiene. A related late write: the refresh copied the caller's Python snapshot, so two refreshes finishing out of order could write an **older name** back into the household-visible row.

Constraints: the unshare paths (`projection._unproject_uuid_pk` via `routes/scope.py`, `sharing_registry`, the document cascade) delete the row first and the Qdrant point after, and take no per-entry lock. Postgres runs autocommit outside `transaction()`. Qdrant writes use the client default `wait=True`. Holding a row lock across an embedding call and a Qdrant write would block a member's unshare behind Ollama.

## Decision

The refresh never inserts, and copies from the live source row. A new `projection.refresh_entity_projection(src, *, target_scope, actor)` runs one `UPDATE entities p SET name = s.name, entity_type = s.entity_type, aliases = s.aliases, context_tags = s.context_tags, mention_count = s.mention_count, updated_at = NOW(), graph_projected_at = NULL FROM entities s WHERE s.entity_id = %s AND s.user_id = %s AND s.scope = 'personal' AND s.published_from IS NULL AND p.published_from = s.entity_id AND p.user_id = s.user_id AND p.scope = %s RETURNING p.entity_id, p.name, p.entity_type`. When no row comes back it embeds nothing and writes nothing to Qdrant. When a row comes back it embeds the returned name and kind, upserts the point (payload from `RETURNING`), then re-checks that the row still exists and deletes the point if it does not. If the re-check itself fails it deletes the point (fail closed) and raises, so the caller logs an ERROR. `_refresh_shared_projections` calls it per scope and no longer calls `project_entity`. `_refresh_search_point` re-checks the personal row after its upsert and deletes the point if the row is gone. On a re-check **error** it keeps the point, because readers re-confirm the row (and the LUM-966 tombstone sweep removes it for `delete_entry`). `project_entity` stays the publish path. The rule: **removers delete the row then the point; refreshers update from the live source row, write the point, then re-check the row.** With `wait=True` writes, one side always removes the point. The update-only UPDATE is the fix for the leak; the Qdrant re-checks are defence in depth.

## Alternatives Considered

- **Update-only without the shared re-check (the issue as written):** closes the row leak. An unshare between the UPDATE and the Qdrant upsert would still leave a point with no row; harmless while readers re-confirm rows, a leak as soon as one does not. The INSERT-failure rollback in `_insert_projection_or_rollback_qdrant` never fires on an update-only path. Kept the re-check as cheap defence in depth.
- **Update from the caller's snapshot (the pre-arbitration plan):** two refreshes finishing out of order write an older name into the household-visible row. Rejected for the one-JOIN live-row copy.
- **Shared re-check fail-open, or a three-way return:** fail-open is defensible while readers re-confirm rows; kept fail-closed (rare, self-heals on the next edit) and made it raise so the cost is visible.
- **Lock refresh and unshare (row lock or advisory lock):** same safety, but it holds a lock across the embedder and Qdrant and needs every unshare path, including the already-locked document cascade, to opt in.
- **Outbox / reconcile for `entities` points:** solves general dual-write drift; disproportionate for this race and explicitly out of scope.
- **Soft-delete or version column on projections:** changes how unsharing works for every reader.

Full detail: `.cursor/explorations/LUM-1023-entity_refresh_reshare_race.md` (devtools).

## Consequences

- Easier: an unshare or delete can no longer be undone by a late edit refresh. All five callers are fixed without changes because they share the two helpers. Folding `graph_projected_at = NULL` into the UPDATE makes "refreshed" and "marked for graph re-projection" atomic.
- Harder: tests that patched `project_entity` to observe the refresh must observe `refresh_entity_projection` instead.
- Easier: the household copy always carries the entry's current name, whatever order refreshes finish in.
- Residual, accepted: unshare → re-share → the refresh's re-check delete can leave a shared row without its point. That is the benign inverse the projection module already accepts (no leak; the next edit, publish or unpublish restores it). A Postgres error on the re-check does the same, logged at ERROR.
- Residual, accepted: Qdrant point payloads can still be upserted out of order (older name in the payload/vector until the next edit). Readers display the re-confirmed row, so nothing older is shown.
- Future chunks: any new edit-then-refresh path for a projected resource (notes, sessions, signals, a future entry split, LUM-968) must use the update-only + write-then-re-check rule, never `project_*`.

## Revisit conditions

- **Invariant:** every reader of the `entities` Qdrant collection re-confirms the hit against Postgres before using it. If a reader starts trusting payloads (an MCP tool, a Lumogis Search fast path), the shared re-check becomes load-bearing and the "re-check delete itself fails" residual becomes a leak. Re-examine then (reconcile, or make that reader re-confirm).

- If any unshare/delete path starts deleting the Qdrant point **before** the Postgres row, the re-check ordering no longer covers it. Re-examine, or move to a lock.
- If the Qdrant adapter switches to `wait=False` (or a replicated Qdrant with async replicas is supported), the write-then-re-check argument needs a read-your-writes guarantee. Revisit.
- If `entities` points drift from Postgres in ways beyond this race (a reconcile is needed anyway), replace per-path re-checks with an outbox/reconcile (Option D).

## Status history
- 2026-12-03: Draft created by /explore (headless, LUM-1023)
- 2026-12-03: Revised during /review-plan --arbitrate R1 — threat model corrected (the leak is the re-inserted row; readers already re-confirm Qdrant hits, so the re-check is defence in depth); the refresh UPDATE copies from the live personal row so a late refresh cannot write an older name into the household copy; a shared re-check error deletes the point and raises (visible ERROR); reader re-confirmation recorded as a revisit invariant.
- 2026-12-03: Finalised by /verify-plan — implementation confirmed decision (`orchestrator/services/projection.py` `refresh_entity_projection`, `orchestrator/services/entity_edit.py` `_refresh_search_point` / `_refresh_shared_projections`; unit R1–R11, E1–E7; live L12a–L12g on real Postgres, each with a recorded negative control)
