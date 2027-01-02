# ADR-345: An entry's connections come from Postgres in every graph mode, and the map is a drawing of that list

**Status:** Finalised
**Created:** 2026-12-14
**Last updated:** 2026-12-14
**Decided by:** exploration (claude-opus-5-5); revised in plan review (round 1)
**Finalised by:** verification 2026-12-14 (claude-opus-5-5)

**Builds on:** [ADR 263](263-lum-964-kg-entity-routes-graph-mode.md) (entry routes work the same in every graph mode), [ADR 266](266-lum-161-entity-browser.md) (What Lumogis knows; the graph lags a rename), [ADR 272](272-lum-966-entity-delete-wont-learn.md) (entry delete and Hide), [ADR 299](299-lum-1016-one-look-one-vocabulary.md) (vocabulary), [ADR 309](309-lum-1061-settings-structure.md) (the member "Knowledge graph" line and `knowledge_graph_on`).

**Linear:** LUM-196

## Context

The entry page in "What Lumogis knows" showed a "Related" list read from `edge_scores`. Only the weekly quality job fills that table, and the job scored only the `default` user. It is scheduled only when the knowledge graph runs (in-process in Core, or in the graph service). On a default install, with the graph off and sign-in on, the list was always empty. It also could not say why two entries are linked. The household view agreed for this theme is a "Connections" section that explains each link with the items both entries appear in, plus a map of the entry and its connections on request. Graph data in FalkorDB is a projection: it carries no evidence items, no per-member Hide, and lags a rename until the daily reconcile.

## Decision

An entry's connections are computed on request from `entity_relations`: two entries are connected when the same member's relations point at the same document, chat or note. Only items the viewer can open count, using the same joins as "Mentioned in", so notes count only for their owner. Each neighbour is mapped to the row the viewer sees and filtered with `visible_filter` and `not_hidden_sql`. A Core route, `GET /api/v1/kg/entities/{id}/connections`, looks entries up by id only and returns, per neighbour, counts per kind, the newest date and up to three example items. It is capped at 25 neighbours by default (50 at most). It does not read `edge_scores` or FalkorDB, and works the same in every graph mode. The entry page's "Related" becomes "Connections", grouped by kind with a "why" line per row. "Show as map" draws the strongest of the same rows, at most twelve, as an SVG radial picture (the entry in the centre, connections on one ring, coloured by kind with a legend); the list below it stays complete. It adds no graph library, and its entries are real links. Phones and screen readers use the list. The map button shows only with the knowledge graph on; with it off, one line says the map is available when the graph is on and who can turn it on. The weekly edge scoring runs once per member, so graph-side scores also work with sign-in on, but Connections does not depend on it. Graph chat context and the `query_graph` tool's ego mode drop neighbours the member has hidden.

## Alternatives Considered

- **`edge_scores` with the graph off, the graph service's ego network with it on:** there is no data with the graph off, because nothing schedules the scoring job, and neither source can say why two entries are linked.
- **Order by graph-side PPMI scores when present:** the order would change with the graph mode and the week; deferred until hub entries are a real problem.
- **Cytoscape.js for the map:** 139 KB gzipped, and a canvas renderer without focusable links or theme colours, for a drawing of at most 13 points.
- **A force layout (d3-force, force-graph):** needed only to draw links between neighbours or a second ring of depth. Kept as the upgrade path.
- **A whole-graph explorer page:** ruled out for members by the theme's exploration (noise, no explanation). *Superseded by [ADR 443](443-lum-1184-map-of-memories.md): a map that draws links only for what is chosen.*
- **Two rings of up to 25 points on the map:** labels of the inner ring crossed the outer ring and outer labels overlapped; the map draws twelve and says the rest are in the list.

## Consequences

- **Easier:** Connections works on every install, including the default with the graph off. Hide, delete, unshare, split and merge show on the next page load. Each link can be explained and opened. The map adds no dependency to the public tree, and follows the stylesheet in light and dark themes.
- **Harder:** busy entries (a household name in every document) get long lists. The cap and count-based ordering are the only defence until PPMI ordering is added. Links between two neighbours are not drawn.
- **Chat context changes with sign-in on.** Once the weekly job has scored each member, `ego_network` drops that member's scored edges below `graph_edge_quality_threshold` (default 0.3), so chat names fewer, stronger related entries, as it already did for the single-user account. Constraint checks and deduplication in the same weekly job still run for `default` only.
- **Hide in graph output is partial.** Chat context, `query_graph` ego and name lookups honour Hide; intermediate entries on a `query_graph` path and the neighbours of the graph service's name-based viz routes do not. Those viz routes and the superseded `/related` route have no caller in Lumogis Web and go with the legacy graph page clean-up.
- **For future work:** member-facing entry pages read Postgres, not FalkorDB. The graph stays a projection for chat context and analysis. An entry-scoped chat can reuse the same connections function. Pushing renames to the graph at once is no longer needed for the map.
- **Measured at verification:** on a seeded household of 10,000 entries, 60,000 relations and 10,000 documents, the connections query took 2.8 ms and the examples query 1.2 ms, both served by the `entity_relations` and `entities` indexes.

## Revisit conditions

- If one entry's connection query takes more than about 50 ms at the 95th percentile on a real household (for example, tens of thousands of relations for one member), precompute per-member co-occurrence in every graph mode instead of reading it live.
- If members ask to see how their connections relate to each other, more than twelve connections on the map, or a second ring, move the map to a force layout (d3-force) with label placement.
- If hub entries push useful connections below the cap in real households, add a live PMI term to the ordering.
- If a whole-graph or admin explore view is wanted, reconsider a graph library (Cytoscape.js) for that view only.

## Status history
- 2026-12-14: Draft created in exploration
- 2026-12-14: Revised during plan review, round 1 — the map draws at most twelve connections on one ring, because a second ring of up to 25 points put labels across each other; the list stays complete.
- 2026-12-14: Finalised by verification — implementation confirmed the decision. Added from the implementation: the effect of per-member scoring on chat context and the partial reach of Hide in graph output (Consequences), and the query timings on a seeded household.
- 2026-12-27: The line that rules out a whole-graph page is superseded by ADR 443.
