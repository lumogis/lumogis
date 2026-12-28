# ADR-346: Retire the legacy graph pages; graph admin jobs move into Lumogis Web Settings

**Status:** Finalised
**Created:** 2026-12-14
**Last updated:** 2026-12-15
**Decided by:** exploration (claude-opus-5-5); direction (path iii) chosen by Thomas on 2026-12-08; revised in plan review (round 1)
**Finalised by:** verification 2026-12-15 (claude-opus-5-5)

**Builds on:** [ADR 256](256-lum-941-graph-page-vendored-scripts.md) (the vendored graph-page scripts, now deleted), [ADR 265](265-lum-915-graph-service-auth.md) (graph-service auth; its HTML exemption goes), [ADR 299](299-lum-1016-one-look-one-vocabulary.md) (vocabulary), [ADR 309](309-lum-1061-settings-structure.md) (Settings structure), [ADR 345](345-lum-196-entry-connections-map.md) (the entry page's Connections, which replaced the graph tab and `/related`).

**Linear:** LUM-960

## Context

The legacy Knowledge Graph management page was served by Core at `/graph/mgm` and by the graph service at `/mgm`. It was the only UI for three admin jobs: the review queue, stop phrases and graph tuning. Through the household front door it showed nothing. Caddy's site-wide policy allows only same-origin script files, and the page ran inline Alpine code. With sign-in on, a browser navigation carries no Bearer token and got 401. Core's port is loopback-only, so LAN admins had no workaround. Its Graph tab called graph-service routes (`/graph/ego`, `/path`, `/search`, `/stats`) that Core never served. The entry page's Connections list and map (ADR 345) replaced that tab.

Keeping the page meant a CSP-clean rewrite plus a cookie path for admin HTML. That option was rejected. Dropping the three jobs was rejected too.

## Decision

Lumogis Web hosts the three jobs over Core's existing admin routes, called with the web client's Bearer token:

- The household **stop phrases** become the admin Household view of Settings → "Names Lumogis won't learn".
- The **review queue**, **fine-tuning** settings and a small **background jobs** section go on the admin Settings → Knowledge graph page. The review queue and the entity settings show in every graph mode; graph-only settings show when the graph is on. Fine-tuning shows only settings that something reads in that mode; four stored settings that nothing honours stay hidden.
- "Run the weekly check now" is offered only when Core's own copy of the job is the one that runs (graph off, or in-process). With the separate graph service, that service runs the check on its own schedule, and running Core's copy beside it would write the same scores twice.

Then the following are deleted:

- both copies of the management page and their vendored scripts;
- Core's `/graph/assets`;
- the graph service's by-name viz routes and the two settings that only they read;
- Core's superseded `/api/v1/kg/entities/{id}/related`, without a deprecation period: nothing in the project calls it, the entry page's Connections replaced it, and Lumogis is before 1.0.

No new route, CSP exception or cookie path is added. `/dashboard` is not changed beyond a readable error message; its retirement stays with the library-folder work.

## Alternatives Considered

- **Everything on the Knowledge graph page:** the household stop-phrase list would sit away from each member's own list, under a name that suggests it needs the graph.
- **Typed `/api/v1/admin/kg/*` routes first:** a contract migration with no user gain. It is better done when `/dashboard`, the other caller of the root routes, is retired.
- **A CSP-clean page with cookie auth:** keeps two UIs, needs a new auth path, and the CSP build of Alpine forces a rewrite anyway.
- **Making `/dashboard` CSP-clean or loosening its CSP:** a large rewrite of a page that is being retired, or a weaker policy on an admin page that still fails with sign-in on.

## Consequences

- **Easier:**
  - Admins manage the review queue, stop phrases and tuning from any device, through Caddy, with sign-in on.
  - The tools sit under the same design system as the rest of Settings.
  - The graph service exposes no HTML and no by-name browsing routes, and its auth exemptions shrink.
- **Harder or gone:**
  - There is no operator HTML page for the graph.
  - By-name ego and path browsing over HTTP is gone; tools and chat keep `query_graph`.
  - Integrators who read the capability manifest's `management_url` get nothing unless `KG_MANAGEMENT_URL` is set.
  - An API client that used `/related` breaks; there is no deprecation period. The OpenAPI breaking-change check reports the removed path once against a base that still has it; that red is expected.
  - Admins can now see every member's waiting entries by name, with the owner's email, and keep, discard or merge them. The server always allowed this; with sign-in on, no page reached it until now. This is a deliberate household-admin power, not a side effect.
  - The settings API still checks each key alone: an API client can store `entity_quality_lower` at or above `entity_quality_upper`. The Settings page refuses that order. A non-finite number (`nan`, `inf`) is now refused by the server.
  - The legacy page's quality-metrics panel has no Web home; `/dashboard` still shows it.
- **Future work must know:**
  - Privacy tests that observed the graph through the viz routes now observe through `ego_network` / `query_graph`; new graph privacy tests do the same.
  - The root `/kg/*` and `/review-queue` routes now have a Web caller and must stay stable until they move under `/api/v1/admin/`. Their hand-written client is `clients/lumogis-web/src/api/kgAdmin.ts`.
  - The Settings page shows a setting only when it has an entry in `clients/lumogis-web/src/features/admin/kgAdminCopy.ts`; a new server setting is invisible in Web until it gets one.

## Revisit conditions

- When `/dashboard` is retired (library folders in Web), move the root `/kg/*` and `/review-queue` routes under `/api/v1/admin/` with typed clients.
- If the forked graph quality modules converge and the graph service's own `/kg/*` admin routes go, recheck that Core's routes are the only settings writers.
- If a member-facing whole-graph explorer is ever wanted again, it needs a by-id, Hide-aware route in Core, not the deleted by-name viz routes.

## Status history
- 2026-12-14: Draft created in exploration
- 2026-12-14: Revised during plan review, round 1 — recorded the admin reach into members' waiting entries and the removal of `/related` without a deprecation period; fine-tuning limited to settings something reads; the weekly-check button limited to the modes where Core runs the job.
- 2026-12-15: Finalised by verification — implementation confirmed the decision. Added from the implementation: the per-key settings check and the non-finite refusal, the quality-metrics panel left on `/dashboard`, and where the Web client and setting labels live (Consequences).
