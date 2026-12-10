# ADR-319: Dead scripts and pages are deleted from `dev`; live legacy pages stay until Lumogis Web replaces them (LUM-1067)

**Status:** Finalised
**Created:** 2026-12-07
**Last updated:** 2026-12-07
**Decided by:** exploration, planning and plan review (LUM-1067, headless)
**Finalised by:** verification 2026-12-07 (claude-opus-5-5)
**Relates:** [ADR 318](318-lum-1066-public-export-maintainer-tooling.md) (strip-lists the maintainer tooling that is still needed; this ADR deletes what is not), [ADR 010](010-ecosystem-plumbing.md) (now the only record of the sync/async debt that `DEBT.md` summarised)

## Context

The LUM-1064 audit found files in the published tree that nothing needs: scripts written for one ticket, a spike harness, unreferenced operator scripts, an M2-era debt register, and legacy admin pages that might be dead. LUM-1066 strip-listed the maintainer tooling that is still needed (ADR 318). This decision covers the rest: what is deleted from `dev`, and what stays.

These constraints shape the decision:

- The issue's own condition says the legacy pages go only "if Lumogis Web covers what they do".
- Some files named after a ticket are live gates or user-facing tools.
- Three open issues touch the same files: LUM-960 (the legacy pages behind Caddy), LUM-893 (library folders in Web) and LUM-1069 (root compose files).

## Decision

- **Delete** what has no live caller:
  - `scripts/smoke_test_m2.sh`, which no longer worked (the backfill route moved to the graph service).
  - The three matrix helpers under `scripts/testing/`. `scripts/check-coverage-matrix.mjs` checks the matrices.
  - `scripts/spikes/`. The harness is recoverable with `git log --diff-filter=D -- scripts/spikes`.
  - `scripts/check-rename-export-atomic.sh`, together with its strip-list line and its entry in `EXPECTED_MAINTAINER_TOOLING`. The list now has 33 entries.
  - The two LUM-293 bank migration scripts (`backfill-qdrant-bank-from-postgres.py`, `migrate-falkordb-lumogis-to-personal.py`). No public release can hold pre-bank data: public went from 0.4.0 to 0.12.0, and MCP memories first shipped in 0.9.0, after LUM-293.
  - `scripts/generate-desktop-tauri-icons.py`. The Tauri CLI's `icon` command does the same job; the Lumogis Search README says how.
  - `docs/decisions/DEBT.md`. Its one open item is already in ADR 010 § "Known technical debt".
  - `orchestrator/static/graph_viz.html` and the graph service's `GET /graph/viz` handler. No image contained the page, so the handler returned 404 on every install. The path now gets FastAPI's default 404.
- **Rename** the two live scripts that were named after internal tickets, with no alias for the old names:
  - `scripts/verify_lum_811.sh` becomes `scripts/verify-email-live.sh` (`make verify-email-live`). The `LUM811_*` variables and the `lum811-greenmail` container name stay, because CI and operator shells set them and the script finds a running container by that name.
  - `scripts/zap-rc-baseline-lum318.sh` becomes `scripts/zap-baseline.sh` (`make zap-baseline`). Its block that posted to Linear is removed, so the script no longer reads `LINEAR_API_KEY` or calls an outside service.
- **Keep** what is live:
  - The Cursor MCP installer and the coding-bank fixture seeder. Both are product, because Cursor the editor is a supported MCP client.
  - `orchestrator/benchmarks/` (`make bench-recall`, LUM-532).
  - The activepieces and playwright compose overlays. Both are user-facing; `docker-compose.playwright.yml` is the page-fetch browser, not a test file.
- **Keep `/dashboard` and `/graph/mgm`.** Lumogis Web has no UI yet for library folders, stop phrases, KG settings or the KG review queue. Their retirement belongs to LUM-893 and LUM-960.
- **Fixed in passing:** the Cursor MCP installer, the `lumogis-mcp` README and two bridge messages no longer name an unpublished doc path; they point at Lumogis Web → Settings → Connected AI apps. The recall benchmark's fixture no longer names an internal repository.

## Alternatives Considered

- **Delete the whole candidate list, the pages included.** Rejected: households would lose things Web cannot do yet.
- **Delete the scripts only, and leave `graph_viz.html` to LUM-960.** Rejected: the page was dead, so deleting it needed no decision.
- **Strip-list the files instead of deleting them.** Rejected: strip-listing is for files that are still needed on `dev` (ADR 318).
- **Rename the `LUM811_*` variables and `test_lum811_verification.py` too.** Rejected: CI and operator shells set those variables, and no household reads them.

Full comparison: the LUM-1067 exploration.

## Consequences

- The published tree loses 15 dead files, two command names stop exposing internal ticket numbers, and no published script talks to the issue tracker.
- An install that still has a FalkorDB graph named `lumogis` (from before June 2026) must recover the migration script from git history.
- `FALKORDB_GRAPH_NAME` stays. It is deprecated for routing and is only the store's default graph name when no name is passed; both `falkordb_store.py` copies now say so.
- The "Graph Viz ↗" link on both `graph_mgm.html` copies now leads nowhere. LUM-960 removes it when it reworks the page.
- `test_graph_page_assets.py` floors are now 4 pages and 4 vendored script tags, equal to the real counts.
- Future work must know:
  - `/dashboard` is still the only UI for library folders.
  - `/graph/mgm` is still the only UI for stop phrases and KG settings.
  - Removing either page needs the Web replacement first (LUM-893, LUM-960 / LUM-196).

## Revisit conditions

- LUM-893 ships library folders in Web: retire `/dashboard`.
- Web gains stop phrases, KG settings and the KG review queue: retire `/graph/mgm` in both copies (LUM-960).
- An install reports a legacy `lumogis` FalkorDB graph: restore the migration script from history for that install only.

## Status history

- 2026-12-07: Draft created in exploration (LUM-1067)
- 2026-12-07: Finalised by verification — implementation confirmed the decision. One wording change from the plan: the `FALKORDB_GRAPH_NAME` comment says the variable is ignored for routing (`config.get_graph_store` only warns about it), not that it is a routing fallback.
- 2026-12-07: References reworded for the public tree (no change to the decision).
