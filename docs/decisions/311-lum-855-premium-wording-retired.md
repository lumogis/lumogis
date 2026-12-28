# ADR-311: "Premium" is not a product tier — shipping docs say the knowledge graph is optional and included
**Status:** Finalised
**Created:** 2026-12-05
**Last updated:** 2026-12-05
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-05 (claude-opus-5-5)
**Plan:** none — shipped before formal plan / verify cycle for this chunk
**Linear:** LUM-855 (the decision this completes; no new issue)
**Amends:** [ADR 002](002-graph-store-falkordb.md) — its Context paragraph is superseded (see Decision)
**Relates:** ADR 229 (KG relicensed to AGPL and published; listed ADR 002's "premium framing" as amended)

ADR 229 is kept outside this repository; [ADR 239](239-lum-855-kg-publication-as-built.md) says what shipped.

## Context

ADR 229 made the knowledge graph AGPL-3.0-only and put it back in the public export. It
listed ADR 002's "premium framing" among the passages it amended, but only ADR 002's
Consequences section was rewritten. Its Context paragraph still says the Falkor-backed graph
and its wiring "ship as a **premium capability available separately** from the minimal public
AGPL snapshot", and the two sections now contradict each other.

The same framing survived in public-shipping prose. The README's "What it does" table did
not name paperless-ngx, email, the knowledge graph or the phone app, and the reference manual
called optional features "premium" in four places. On 2026-12-05 an outside AI market analysis
of Lumogis concluded that the graph "needs a premium plugin or a premium graph service" and
that there was no paperless connector. Both statements were false in 0.15.0. The analysis
mostly read a stale (0.11-era) index, but these passages in the current tree would mislead a
fresh read the same way.

## Decision

Public-shipping prose does not describe any Lumogis feature as "premium". The knowledge graph
is described as **optional and included (AGPL-3.0-only)**: off by default
(`GRAPH_MODE=disabled`), turned on by an admin under **Settings → Knowledge graph**.

- **ADR 002's Context paragraph** ("premium capability available separately …", and "Where
  the premium Falkor reference is used") is superseded by this ADR and ADR 229. Read it as:
  the Falkor-backed reference implementation and its wiring ship in the public AGPL tree.
  ADR 002's Protocol decision (`ports/graph_store.py`, FalkorDB as the reference backend)
  stands. Retrospective does not edit existing ADRs, so ADR 002 keeps its text and this
  record carries the correction.
- **`docker-compose.premium.yml` keeps its name.** Renaming it would touch install docs,
  `COMPOSE_FILE` values on running installs, scripts and tests. Wherever the name appears in
  prose, the docs say it is historical: the overlay's own header, the README optional-services
  table and the reference manual's stack line.
- **Internal identifiers keep their names** (`services.kg_premium_core`,
  `docker-compose.parity-premium.yml`). They are code, not product copy.
- **The README summary table lists what ships**: paperless-ngx, email, knowledge graph and
  phone rows were added, and routines were added to Actions (commit `db30473f`).

### As-implemented surface (commit `db30473f`, `dev`)

- `README.md` — "What it does" rows: Paperless-ngx (ADR 054, isolation test ADR 056), Email
  (ADR 178), Knowledge graph (ADR 229, entity sharing ADR 158), Phone; the optional-services
  table notes the historical overlay name.
- `docs/LUMOGIS_REFERENCE_MANUAL.md` — "optional premium overlays" → "optional Compose
  overlays"; the stack line names the graph overlay and says the name is historical; the
  capability decision guide drops "premium" from "heavy, optional, separately packaged".
- `CHANGELOG.md` `[Unreleased]` → Changed: one line.

## Alternatives considered

- **Rename `docker-compose.premium.yml`** (for example to `docker-compose.graph.yml`). Not
  chosen now: it breaks the `COMPOSE_FILE` values on existing installs for a naming gain the
  prose note already gives. Revisit with the conditions below.
- **Edit ADR 002 in place**, as ADR 229 did for its Consequences section. Not chosen:
  Retrospective only writes new ADRs; this record supersedes the paragraph instead.
- **Leave it**: rejected. The stale wording now produces wrong public statements about
  Lumogis.

## Consequences

- A reader of the README sees paperless-ngx, email, the graph and the phone app without
  opening `docs/capabilities.md`.
- New public-shipping docs must not call a feature "premium" or imply a paid tier unless a
  later ADR introduces one (ADR 229 records there is no entitlement enforcement in the
  product).
- ADR 002 still contains the stale paragraph. Anyone citing ADR 002 for licensing or
  distribution must cite ADR 229 and this ADR with it.
- Public readers see the change only after the next promotion `dev` → private `main` → public.

## Revisit conditions

- A paid tier or entitlement check is introduced → this ADR's wording rule must be
  re-decided in that ADR.
- A compose-file reorganisation already breaks `COMPOSE_FILE` values (for example a Release
  file layout change) → rename `docker-compose.premium.yml` in the same change.

## Linear linkage (Product OS)

- **Existing issue:** LUM-855 — the decision this completes. No comment or status change made.
- **New issue needed:** no. The overlay rename is recorded under Revisit conditions and at the call site (the overlay header and doc notes); it is considered, not filed.
- **Historical evidence only:** yes.

## Testing retrospective

- **Added/changed:** none (docs only).
- **Run:** `npx vitest run tests/docs tests/copy/installCopy.test.ts` in `clients/lumogis-web` — 2 files, 50 tests passed (the user-docs check pins Settings menu paths in docs; it does not read `README.md`); `git diff --check` clean; every new README link target exists on disk; `scripts/check-dev-release-doc-sync.sh` reports drift on `docs/capabilities.md` between `origin/main` and `origin/dev`, which predates this change.
- **Gaps:** no check stops "premium" product wording from returning to shipping docs, and the user-docs menu-path check does not cover `README.md`. Considered, not filed: both are cheap to catch in review, and the wording rule is recorded here.
- **`docs/testing/automated-test-strategy.md`:** no update needed.
- **Release skills:** no change needed.

## Status history

- 2026-12-05: Finalised by retrospective.
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-08: Amended by [ADR 321](321-lum-1069-public-repo-root-tidy.md) — the overlay, the parity overlay, the service module and the test folder lose "premium" (`docker-compose.graph.yml`, `tests/compose/docker-compose.parity-graph.yml`, `services.graph_query_proxy`, `orchestrator/tests/graph/`); this record's "keeps its name" bullets no longer hold. The wording rule stands.
- 2026-12-25: links to ADR 229 became plain text; that record is no longer in this repository (no change to the decision).
