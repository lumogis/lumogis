# ADR-064: Fixture tests for exploration ↔ Linear linkage checker (devtools)

**Status:** Finalised
**Created:** 2026-05-23
**Last updated:** 2026-05-23
**Decided by:** exploration + planning LUM-88; finalised by verification 2026-05-23

## Context

LUM-10 shipped a read-only exploration linkage checker (read-only exploration ↔ Linear linkage checker) without a committed automated harness. Sibling Product OS scripts (the evidence-index checker and the reconcile script) already use `node:test` companions. LUM-88 closes that gap in the maintainer tooling repo only: subprocess black-box tests against `--json`, committed fixtures, and registry rows so the checker with `--require-classified` exits **0** on a clean tree (including waivered legacy retros without YAML frontmatter).

## Decision

1. **Harness:** a test file using `node:test`, `spawnSync(process.execPath, [CHECK, ...args], { cwd: DEVTOOLS_ROOT })` (no `shell: true`), asserting on parsed `--json` (`findings`, `errors`, `warns`, per-finding `id` / `severity` / `path` where applicable).
2. **Fixtures:** Committed YAML plus `mkdtempSync` under `os.tmpdir()` for ephemeral registry paths and `--exempt-baseline` smoke (including a short-lived probe file removed in a `finally` block).
3. **Registry hygiene:** The grandfather registry gains **`active`** rows for **LUM-201** / **LUM-275** explorations and **`historical`** + **`waiver: true`** rows for six legacy `*_retro.md` files, matching the plan’s explicit path list.
4. **Discoverability:** the script's README documents how to run the test.

## Alternatives considered

- **Vitest** — rejected: unnecessary dev-dependency and runner split for stdlib-covered CLI tests.
- **Inline `--self-test` on the checker** — rejected: couples production script and test code; breaks LUM-86 / LUM-87 precedent.
- **Pytest in the product repository** — rejected: violates devtools-only scope and product/runtime boundaries.

## Consequences

- Regressions in registry parsing, severity mapping, `--require-classified`, or `--exempt-baseline` are caught by `node --test` before merge.
- **`node:test` remains the only harness** for the scripts in this family; do not introduce Vitest/Jest/Mocha for sibling scripts without a new ADR.
- Grandfather **`waiver: true`** rows remain the supported path for legacy retro markdown without YAML until retrospective emits frontmatter (revisit in draft ADR conditions).

## Status history

- 2026-05-23: Draft created via exploration LUM-88.
- 2026-05-23: Finalised by verification — implementation matches decision; canonical copy is this file (numbered **064** to avoid collision with **ADR-063** `063-lum-248-stack-control-pytest-parity-closure.md` on the Product OS line).
- 2026-12-07: public-boundary wording (LUM-1065)
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-08: References reworded for the public tree (no change to the decision).
