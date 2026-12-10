# ADR-321: Test and CI compose files live in `tests/compose/`; the "premium" names become "graph" (LUM-1069)

**Status:** Finalised
**Created:** 2026-12-07
**Last updated:** 2026-12-08
**Decided by:** exploration, planning and plan review (LUM-1069, headless)
**Finalised by:** verification 2026-12-08 (claude-opus-5-5)
**Amends:** [ADR 311](311-lum-855-premium-wording-retired.md) (its "`docker-compose.premium.yml` keeps its name" and "internal identifiers keep their names" bullets)

## Context

The repository root held 34 `docker-compose*` entries. Only the base file, the optional
install overlays and the three override templates are for people running Lumogis. The rest
are test, CI, release-candidate and parity stacks. ADR 311 retired "premium" as product
wording but kept the overlay, a test folder and a service module under that name, because
renaming the overlay breaks the `COMPOSE_FILE` value of checkout installs that use it. Its
revisit condition was a compose-file reorganisation that **already breaks** `COMPOSE_FILE`
values. Moving test and CI files breaks no household `COMPOSE_FILE`, so that condition is not
met here. The project owner chose to retire the "premium" names in the same clean-up of the
public repository anyway, and to absorb the cost ADR 311 named with an automatic `.env` edit
during the checkout update.

Compose resolves every relative path in a merged file, including the path to an `include:`,
against the project directory. That is the folder of the first `-f` file. A file merged after
the root `docker-compose.yml` can therefore move to a subfolder without any content edits. A
file used on its own takes its own folder as project directory, and with it its own `.env`
lookup. Several checks select compose files by a root-level glob or by exact root names, so
a move can silently drop files from them.

## Decision

1. **Layout.** The root keeps the compose files a household or contributor uses directly:
   `docker-compose.yml`; the overlays `ghcr`, `gpu`, `falkordb`, `graph`, `stt`, `litellm`,
   `egress`, `playwright`, `activepieces` and `dev`; and the three
   `docker-compose.override.yml.{linux,macos,windows}` templates. Every test, CI,
   release-candidate, parity, policy-fixture and backup-roundtrip compose file lives in
   `tests/compose/` and keeps its `docker-compose.*.yml` basename. A new root compose file is a
   deliberate choice: a test pins the root set.
2. **Paths.** Files in `tests/compose/` that are merged after the root file contain
   root-relative paths and are always invoked with the root file first. None of them uses
   `include:`: the test overlay's redundant `include:` of the base file is removed, because the
   compose policy checker resolves `include:` against the including file's folder, not the
   project directory, and a test pins this. The few files used on their own are invoked with
   `--project-directory` set to the repository root, so they read the root `.env` and resolve
   paths as before.
3. **Names.** "premium" no longer names a file, folder or module:
   - `docker-compose.premium.yml` → `docker-compose.graph.yml`
   - `docker-compose.parity-premium.yml` → `tests/compose/docker-compose.parity-graph.yml`
   - `services.kg_premium_core` → `services.graph_query_proxy`
   - `orchestrator/tests/premium/` → `orchestrator/tests/graph/`

   Identifiers and comments that used "premium" to mean the knowledge graph change with them.
   "premium" in its ordinary sense (an insurance premium) is untouched. Existing ADRs keep
   their text as history, and this record is the rename map.
4. **Existing installs.** Release installs are unaffected: the Release compose file is
   generated and never names the overlay. A checkout whose `.env` `COMPOSE_FILE` names
   `docker-compose.premium.yml` is rewritten to `docker-compose.graph.yml` by `make update`
   (with a backup and a log line). The update then checks that Compose can load the project
   before it records the rollback images, so a value it could not rewrite stops the update
   instead of losing the rollback point. A shell `COMPOSE_FILE` that names the old file stops
   the update before anything changes. The changelog tells checkouts that update another way.

## Alternatives Considered

- A new root `compose/` folder: adds a root entry and does not tell a reader the files are for testing.
- A `.github/` folder: the files are also run locally by Make targets and pytest.
- Dropping the `docker-compose.` prefix when moving: doubles the change for a cosmetic gain.
- "kg" names: jargon to a public reader; the shipping copy, the Release profile and the service already say "graph".
- A one-release `docker-compose.premium.yml` stub that includes the new file: keeps a "premium" file at the root, and Compose rejects a file that is both included and merged directly.
- Folding in the rename of the root API test folder: it carries an open decision about the meaning of the `integration` marker. It is sequenced after this change.


## Consequences

- A visitor sees 14 compose entries at the root instead of 34, and each one is for them.
- Moving a test compose file is a prefix substitution that a grep proves complete. Merged overlays need no content edits.
- Checks that select compose files by glob (the loopback-publish hardening test, the web-e2e path classifier) cover `tests/compose/` explicitly. Changes to test-only compose files no longer require a changelog line.
- Callers of a standalone file in `tests/compose/` must pass `--project-directory`. Without it the stack reads no root `.env` and resolves paths inside `tests/compose/`.
- A checkout that pulls without `make update` and has the graph overlay in `COMPOSE_FILE` gets a "no such file" error from Compose until it edits `.env`.
- A checkout `.env` copied from `config/test.env.example` before this change names the old paths and must be copied again.
- ADR 311's wording rule stands. Its two "keeps its name" bullets are reversed by this record as an owner decision, not under ADR 311's revisit condition, which this change does not meet.
- Checkout installs pay the cost ADR 311 named: a `.env` edit, done by `make update`, or by hand for anyone who updates another way or goes back to an older version.

## Implementation notes

- `scripts/update/common.sh` `migrate_graph_overlay_name` does the `.env` rewrite in pure bash, so CR line endings and a missing final newline survive. It changes only whole `docker-compose.premium.yml` entries on `COMPOSE_FILE` lines (with `=`, ` = `, `:` or `export`, and any path prefix kept), checks that no other line changed, backs `.env` up to `.env.bak-<UTC>` at mode 0600, and writes into the existing file so its owner, mode and ACL stay. A `.env` it would not change is left alone, with no backup and no log line.
- `scripts/update/update.sh` runs the rename and then `docker compose config -q` before `capture_rollback_state`, which otherwise reads a project Compose cannot load as "no services" and drops the last rollback point.
- `orchestrator/tests/test_repo_layout.py` reads tracked paths from git, so a household's untracked `docker-compose.override.yml` never fails it. The "premium" path test skips where git cannot list the tree.
- Proof at implementation: `docker compose config` output identical before and after for 15 merged and standalone sets on Compose v5.6.1 (only `COMPOSE_FILE` and `LUMOGIS_E2E_COMPOSE_FILES` environment values differ, as expected), and `make release-compose` output byte-identical.

## Revisit conditions

- The self-hosted CI runners move to a Compose release that resolves overlay paths or `include:` paths against the overlay's own folder. Re-check every merged set with `docker compose config` before upgrading.
- A future compose file is needed both by households and by CI: it belongs at the root, and the root allowlist test is extended.
- The root API test folder is renamed: `tests/compose/` stays where it is, and only the test modules move.

## Status history

- 2026-12-07: Draft created in exploration
- 2026-12-07: Revised in plan review, round 1 — the Context no longer says ADR 311's revisit condition is met (it is not: the reorganisation breaks no household `COMPOSE_FILE`); the rename is recorded as an owner decision that reverses ADR 311's "keeps its name" bullets. Added: no file in `tests/compose/` uses `include:`, and the checkout update checks that Compose can load the project before recording rollback images.
- 2026-12-08: Finalised by verification — implementation confirmed the decision. One wording fix: the stale-copy consequence names a checkout `.env` copied from `config/test.env.example`, because nothing reads a `config/test.env`.
