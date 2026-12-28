# ADR-344: Split an entry that is really two

**Status:** Finalised
**Created:** 2026-12-14
**Last updated:** 2026-12-14
**Decided by:** exploration (claude-opus-5-5); revised in plan review (rounds 1 and 2)
**Finalised by:** verification 2026-12-14 (claude-opus-5-5)

**Builds on:** [ADR 266](266-lum-161-entity-browser.md) (the member write path for entries), [ADR 270](270-lum-965-entity-merge-undo.md) (merge engine, mention moves and the graph prune), [ADR 272](272-lum-966-entity-delete-wont-learn.md) (names Lumogis won't learn), [ADR 158](158-graph-aware-entity-sharing-lum586.md) (shared copies follow shared documents), ADR 229 (the knowledge graph is AGPL core).

**Linear:** LUM-968

ADR 229 is kept outside this repository; [ADR 239](239-lum-855-kg-publication-as-built.md) says what shipped.

## Context

A member can rename, correct the kind of, merge (with undo) and delete her entries in "What Lumogis knows" (ADR 266, 269, 270, 272). She cannot fix one entry that stands for two real things, such as "Peter" the colleague and "Peter" the neighbour. The merge engine already moves mentions by id (`move_mentions_in_transaction`), and `known_distinct_entity_pairs` already keeps both duplicate finders from proposing a pair. Three facts make split more than "create an entry and move mentions":

- The graph prune that removes edges Postgres no longer backs runs only for entries named in a merge record (ADR 270). A split normally creates none.
- A re-read decides which entry a mention belongs to by name or other name, preferring the entry that already holds a link for that evidence (LUM-994). It then prunes the links the pass did not return.
- Shared copies follow shared documents (ADR 158).

The knowledge graph is AGPL core (ADR 229). No new service, event or dependency is wanted.

## Decision

Split is a member write on the existing path (ADR 266): `entity_edit.split_entry`, owner only, on a personal source row that is not staged, under the member lock and the original's OCC `version`. In one Postgres transaction it:

1. creates the new entry with the member's name, checked by the collision rule (a name equal to the original's is refused as `name_in_use`). The new entry keeps the original's kind and always carries every surface form of the original as other names, plus any the member adds; the server adds them, the request names only the extra ones;
2. moves the chosen links with `move_mentions_in_transaction`, and refuses (`split_takes_all`) a split that would leave the original with no links at all;
3. moves the typed entity edges whose evidence is a moved evidence (self-loops stay on the original);
4. removes the other names the member moved off the original (only other names, never the canonical name: `not_an_other_name`);
5. records the pair as "not the same" in `known_distinct_entity_pairs`, and records the new entry as "not the same" as every entry the original was already recorded as distinct from;
6. lifts any won't-learn block on the new names at its kind (an explicit naming, ADR 272).

After commit it refreshes both search points and the original's shared copies, and re-runs the per-entry quality checks on both. It gives the new entry a document-origin shared copy when a moved document is shared, and, once that copy exists, retracts or downgrades the original's document-origin copy by the existing refcount rule, unless the original still has a link to one of those shared documents. It fires no `ENTITY_CREATED`: that event is per evidence, and the new entry is written unprojected, so reconcile projects it with all its links. The response says whether the new entry's search point was written (`search_ready`).

The graph follows Postgres through reconcile, with no new event, so the map catches up at its daily tidy-up (up to a day), as after a rename. `move_mentions_in_transaction` stamps a new nullable `entities.graph_prune_pending_at` on the entry that lost links. Reconcile treats a stamped entry as stale and prunes an entry that is merge-involved **or** carries the stamp, with ADR 270's prune unchanged. After a successful prune it clears the stamp by compare-and-clear, so a second move during the pass is not lost. Reconcile checks once per pass that the column exists, so an older schema behaves as before. A split leaves no record of its own: the pair row cascades with either entry, and the stamp lives on the row, so `delete_entry` needs no change.

A split survives re-reads because a re-read keeps an evidence on the entry that already holds its link and still answers to the name used, and the new entry answers to every name the original did. For new evidence, and for every lookup that matches other names (extraction's, the chat tool's and the graph tools'), several same-named entries are picked in one deterministic order (`ENTRY_FOR_FORM_ORDER_SQL`): the exact canonical name wins, then the higher mention count, then the id. The graph service keeps its own copy of that order, held equal to Core's by a test.

The dialog suggests groups by evidence. It reads the newest 300 mentions, joins documents, chats and notes that mention the same other entries (single-linkage connected components, ignoring entries found in more than half the items once there are at least four), labels each group of two or more items by its most common co-mentioned names and its dates, and leaves every choice to the member. Routes: `GET /api/v1/kg/entities/{id}/split-suggestions` and `POST /api/v1/kg/entities/{id}/split`.

## Alternatives Considered

- **Widening the prune gate to the "not the same" pairs:** no schema change, but deleting the new entry before the nightly reconcile cascades the pair away, and the original then keeps the moved graph edges.
- **A split record table:** a table whose only reader would be a history line, with the same cascade gap and export renumbering problems as merge records.
- **Pruning every reconciled entry:** makes every rename and new mention pay for a prune almost no entry needs.
- **A split graph event:** a webhook contract that a lost delivery still breaks; rejected for merge undo for the same reason.
- **Recording a split as a reverse merge:** would show an undoable merge that never happened and block real merge undos.
- **Clustering by embeddings or by asking the local model:** links are document-level, so there is no mention text to embed cheaply, and a small local model is slow and unreliable for a hint.
- **Letting the member drop inherited names in the dialog:** a dropped form undoes the split on the next re-read of a moved document that uses it, so inheritance is enforced on the server.

## Consequences

- **Easier:**
  - A member can separate two people or things that Lumogis learned as one.
  - Duplicate finding never proposes them again, nor proposes the new entry with an entry the member already said is not the original.
  - Search, chat context and the entry pages show two entries at once.
  - Any later mention move between two entries now also cleans up the graph, not only moves after a merge undo.
- **Harder:**
  - Every future writer that moves links or edges off an entry must set the prune stamp (or go through `move_mentions_in_transaction`), or the graph keeps stale edges. A test fails when a statement that moves `entity_relations` appears outside the merge engine.
  - Changes to extraction's entry lookup (for example the junk-entries work) must keep the deterministic order and must not join a "not the same" pair.
- **Impossible:**
  - Undoing a split as such. The way back is merging the two entries, which has its own undo.
  - Showing split history.
- **Residuals (disclosed in the member guide and in code):**
  - The graph catches up at the next daily reconcile (up to a day), as after a rename or a merge undo.
  - Inflated non-zero co-occurrence counts stay until a recount.
  - The household (shared) graph is not pruned beyond what retraction removes. Code-graph edge types that the prune protects are not pruned after a split either; a member's split does not target them.
  - Brand-new evidence naming the shared form goes to the entry with that exact name, and the member moves it otherwise.
  - If the member later removes an inherited name from the new entry, a re-read of a document using that name can bring its link back to the original.
  - A document kept on the original that calls it by a name the member moved off the original goes to the new entry when it is read again.
  - Typed links written by an AI tool without a matching mention stay with the original.
  - The original's description is not rewritten by the split; the new entry starts with an empty description and no memory classification.
  - If Core stops between the split and the retraction of the original's household copy, or the new entry's household copy cannot be written, the original's copy stays; nothing removes it automatically, and the member can stop sharing the original.
  - When a moved document is shared, the household sees the new entry with all its names.
  - Split pairs share other names by design, so the weekly other-name uniqueness check reports them.
  - Because the new entry inherits the original's "not the same" pairs, a dedup run does not propose it with such an entry even when the split-off mentions are in fact that entry; the member merges them by hand.
- **Migration:** one nullable column on `entities` (migration 100), in a migration only; migrations run on every database.

## Revisit conditions

- Members report that suggestions group the wrong items on real data → add Jaccard / average-link clustering or document dates.
- Members report graph lag after a split → add an immediate per-entity re-project (the same trigger as ADR 270).
- Members ask to undo a split, or to see when an entry was split → reconsider a split record.
- A writer that removes MENTIONS or DISCUSSED_IN edges without going through `move_mentions_in_transaction` appears → it must set the prune stamp, or the stamp moves into a trigger.
- Re-reads are found to move links back after a split despite the shared surface forms → add a per-evidence assignment rule to extraction's entry lookup.

## Status history
- 2026-12-14: Draft created in exploration
- 2026-12-14: Revised during plan review, round 1 — no `ENTITY_CREATED` (per-evidence event; reconcile projects the new row); migration only, no `init.sql` mirror; the graph lag stated as up to a day; inherited names always kept (dropping one undid the split on re-read); the chat tool's lookup uses the same order; constraint re-check and a search-ready flag after commit; residuals added.
- 2026-12-14: Revised during plan review, round 2 — the graph tools' entry lookup uses the same order; the original's household copy is retracted only once the new entry's copy exists, and the residual no longer claims a re-read repairs it.
- 2026-12-14: Finalised by verification — implementation confirmed the decision. Added from the implementation: the new entry inherits the original's "not the same" pairs (step 5), so dedup does not re-propose what the member already separated; the code-graph edge residual and the weekly uniqueness-check residual are recorded.
- 2026-12-25: links to ADR 229 became plain text; that record is no longer in this repository (no change to the decision).
