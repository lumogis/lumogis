# ADR-352: One editable copy of the graph quality modules, with a generated twin in the graph service

**Status:** Finalised
**Created:** 2026-12-16
**Last updated:** 2026-12-16
**Decided by:** exploration (claude-opus-5-5); revised in plan review (round 1)
**Finalised by:** verification 2026-12-16 (claude-opus-5-5)
**Amended by:** [ADR 420](420-lum-1181-duplicate-search.md) (2026-12-25): the duplicate search only asks and never merges, it no longer uses vector search, and "Run the weekly check now" works in every graph mode

## Context

The weekly knowledge-graph quality job (edge scoring, orphan and alias checks, duplicate finding) is made of three modules that exist both in Core and in the graph service: `edge_quality`, `deduplication` and `entity_constraints`. Each image is built from its own folder: Core's image contains only `orchestrator/`, and the graph image contains only `services/lumogis-graph/`. Both copies run in a Release install. The graph service runs its copy on the weekly schedule. The "Run the weekly check now" button on Settings → Knowledge graph (shown when the separate graph service does not run the check) and the admin route `POST /entities/deduplicate` run Core's copy inside Core, where duplicate finding can use vector search and merge high-confidence pairs. Every recent fix had to be made in both copies by hand, and one fix (merge refusals and the member lock) reached only Core's copy.

An earlier convergence spec proposed deleting Core's copies of `edge_quality` and `deduplication` and importing the graph tree at run time. Core's image does not contain the graph tree, so that would have silently disabled "Run the weekly check now" in every Release install without the graph service. `entity_constraints` runs on Core's entity-storage path in every graph mode, so it has to stay physically in Core.

The same weekly job ran the orphan check, the alias check and duplicate finding only for the `default` user. On a household with sign-in on, those rows belong to real members, so the steps found nothing.

## Decision

Core's file is the only editable copy of each of the three modules. `make sync-vendored` writes the graph service's copy from it with a "vendored, do not edit" header and a fixed import rewrite (`services.entity_constraints` / `services.deduplication` → `quality.*`). `services.entity_merge` is deliberately left unchanged, so in the graph service a merge attempt fails to import and the pair goes to the review queue. A test fails CI when a graph copy differs from what the generator would write. The canonical files carry the behaviour each process needs: the no-vector-store guard, the merge refusals and the member lock. The weekly job runs every step for every current member who has entries (owners whose account was deleted are skipped; with sign-in off every owner counts), and the admin routes that start or report duplicate finding cover every member, not `default`. Each run of duplicate finding holds a run record for every member from its start, so "a run is in progress" is true for the whole run, and a record left unfinished by a crash stops counting after six hours.

## Alternatives Considered

- **Import the graph tree from Core at run time:** Core's image does not contain the graph tree, so "Run the weekly check now" in Settings would stop working without an error.
- **Copy the source file into the other image at build time:** the image would hold bytes that no test in the checkout exercises, and the two image builds would depend on each other.
- **A shared installable package:** a new packaging layer out of proportion to three modules whose differences are exactly their per-service configuration.
- **Retire the in-process graph mode and forward "Run the weekly check now" to the graph service:** Core's run would lose vector-assisted duplicate finding and automatic merges, and the decision about the in-process mode is open separately.
- **Build vector-store and embedder adapters into the graph service:** adds vector dependencies to an image that keeps them out on purpose, for a gain that Core's run already provides. The configuration docstrings are corrected instead.

## Consequences

- Easier: a fix to any of the three modules is made once. CI names the regeneration command when the copies differ. Both images stay self-contained, and both test trees keep testing what they ship.
- Easier: duplicate finding, orphan checks and alias checks now do something on households with sign-in on.
- Changed on purpose: "Run the weekly check now" (and the in-process weekly job) can now merge clear duplicates inside every member's own entries, with the same thresholds a single-user install has always had. Merges stay within one member's entries, can be undone, and a merge that would change what the household sees goes to review instead.
- Harder: contributors must run `make sync-vendored` after editing these files. The failing test tells them so.
- Unchanged and documented: the scheduled run in the graph service uses type and attribute blocking only and queues every candidate for review. Core's run also uses vector search and merges high-confidence pairs with the automatic-merge origin, keeping the undo record and the refusal of merges that would change what the household sees.
- A live vector-store test now proves that a shared projection, or a point with no scope, is never a duplicate candidate.
- Accepted: a Core or graph-service restart in the middle of a run leaves its records unfinished, so "Run the weekly check now" answers "already running" until they pass the six-hour window. Closing them at start-up was rejected because both processes write the same table and one process's start-up would close the other's live run.

## Implementation notes

- The generator is `scripts/sync_vendored.py`; `make sync-vendored` runs it and `--check` reports stale copies without writing. The CI gate (`orchestrator/tests/test_vendored_models_in_sync.py`) imports the generator's `expected_text`, so the gate and the generator cannot disagree. The two vendored models (`webhook`, `capability`) moved into the same table, byte-for-byte unchanged.
- In `_route_pair` the `entity_merge` import moved out of the merge `try`. Inside it, the failed import in the graph process left `MergeChangesSharing` unbound and failed the whole run at the first high-confidence pair. Only a missing `services` / `services.entity_merge` module is treated as "absent here" (logged at INFO); any other import error is logged at ERROR with its traceback. Both queue the pair.
- The household-wide helpers live in `deduplication`: `relation_members` / `entity_members` (who the job works for), `dedup_run_in_progress` (the one "a run is in flight" check, 6-hour window), `latest_dedup_summary` (latest finished run per member, latest 24-hour batch only), `start_dedup_runs` / `close_unfinished_runs` (a batch owner pre-creates one record per member and closes leftovers in `finally`).

## Revisit conditions

- If the in-process graph mode is retired and Core's run moves to the graph service, the graph service becomes the owner of `edge_quality` and `deduplication`. Drop them from the generator and delete Core's copies.
- If the graph service gains a vector store and embedder (or a callback that lets Core merge for it), revisit whether the scheduled run and Core's run should behave the same.
- If a fourth module needs the same treatment, or the import-rewrite table needs more than a handful of entries, revisit the shared-package option.

## Status history

- 2026-12-16: Draft created in exploration
- 2026-12-16: Revised during plan review, round 1 — the member list excludes deleted accounts; duplicate-finding runs hold a record per member for the whole run; automatic merging across every member's own entries is stated as a consequence.
- 2026-12-16: Finalised by verification — implementation confirmed the decision. The import-absent check is narrower than planned (a missing module only, not any import error with that name), which keeps a broken Core import loud.
- 2026-12-25: Amended by ADR 420 (no automatic merges, no vector search).
