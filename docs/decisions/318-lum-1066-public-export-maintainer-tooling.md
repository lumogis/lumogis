# ADR-318: Release tooling and test-coverage matrices are not part of the published repository (LUM-1066)

**Status:** Finalised
**Created:** 2026-12-07
**Last updated:** 2026-12-07
**Decided by:** exploration, planning and plan review (LUM-1066, headless)
**Finalised by:** verification 2026-12-07 (claude-opus-5-5)
**Amends:** [ADR 079](079-lum-384-test-coverage-matrix.md) (no test-coverage matrix is part of the published repository)
**Relates:** [ADR 254](254-lum-898-public-export-content-gate.md), [ADR 313](313-lum-1065-export-content-denylist.md) (both assumed the main export path list is published; that no longer holds)

## Context

The published source tree has carried the scripts that build and check it, the release and drift checks, the site-page renderer, the ADR-numbering ratchet, about 640 KB of test-coverage matrices with their evidence folder, and the manual release checklist. A reader of the published tree cannot run any of them usefully. ADR 313 had to make the export checker name-free because the checker was part of the published tree. ADR 079 made the core and web matrices part of it. ADR 254 and ADR 313 assumed that the main export path list (`scripts/public-export-strip-list.txt`) is published.

Constraints:

- The export scripts must leave themselves out, and the export must still fail closed when the local list or the content denylist is missing (ADR 313 decision 3).
- The published repository's CI must still pass.
- Two tests in the published tree read the export path list, and one reads the release checklist.
- `dev` must keep running every check that moves.

## Decision

Keep every file in place on `dev` and list it in the main export path list, including the list itself, its loader, the checker and the export script. Both scripts read the lists from their own directory before writing, so listing themselves keeps them out of the output only, and the checker's "listed path present" gate rejects any export where one of them reappears. The local list and the content denylist keep their location, loader and fail-closed signals.

The release-only CI steps (release pre-flight tests and their shellcheck, the coverage-matrix check, the ADR check, plus the export-gate tests) move into a new workflow, `maintainer-checks.yml`, which is itself listed and whose job runs only when `github.repository != 'lumogis/lumogis'`. Their Make targets move into `Makefile.maint.mk`, loaded by the existing `-include Makefile.*.mk`; `verify-public-rc` and `verify-public-rc-full` move with them. That last point was the exploration's open question 1; it was decided at planning (2026-12-07, headless) following the exploration's recommendation, because both targets run only before a publish. No test-coverage matrix is part of the published repository (amends ADR 079).

Tests in the published tree read the export path list only when it is present. The checklist-catalogue test moves into its own file, which is listed. Docs in the published tree are reworded at source and do not describe the listed paths.

## Alternatives Considered

- **Guard steps in place** (`hashFiles` / `[ -f ]`): the published `ci.yml` and Makefile would still name files that are not there.
- **One `scripts/maint/` folder:** about 25 renames, colliding with C and D, and it moves lists ADR 313 keeps in place.
- **Move the export machinery to the tooling repo:** CI on `dev` checks out the app only, so the gate's tests could not run there.
- **Allow-list export:** a redesign, far larger than this change.
- **Merge the two lists:** the local list's presence is a fail-closed signal, and nothing is gained here.

## Consequences

- **Easier:** the published tree holds only what a reader can use. Any release tool that leaks back fails the export gate, because the gate lists itself. ADR 313's revisit condition for this change is met: the lists are resolved next to the checker, the signals are name-free, and the denylist is on the main list.
- **Harder:** contributors to the published repository cannot run the export gate, the ADR ratchet or the matrix check, and the matrices are no longer published coverage evidence. The tests themselves stay published.
- **Future work must know:**
  - "The main export path list is published" (ADR 254, ADR 313) no longer holds.
  - The publish procedure runs the `dev`-side copy of the checker, from the exported commit, against the public checkout.
  - The planned link check in the export checker (LUM-1068) runs from that copy.
  - A new release-only script, or a fixture used only by a listed test, needs a line in the export path list in the same change; a test pins the expected set.
  - A Make target a public workflow runs must not depend on, or call, a target in `Makefile.maint.mk`.

## Revisit conditions

- The export becomes an allow-list: the per-file lines become redundant.
- The release tooling grows past what a per-file list keeps readable (for example more than about 40 lines): revisit one tooling folder.
- Contributors start sending ADRs or coverage changes to the published repository: revisit publishing `check-adr-numbering.sh` or a coverage summary.
- CI on `dev` can check out the tooling repo: revisit moving the export machinery there.

## Status history
- 2026-12-07: Draft created in exploration (LUM-1066)
- 2026-12-07: Revised during plan review (round 1) — wording only, decision unchanged; open question 1 recorded as decided at planning; consequences add the pinned set and the public-target rule
- 2026-12-07: Finalised by verification — implementation confirmed decision (34 listed paths, `maintainer-checks.yml`, `Makefile.maint.mk`; fresh export passes the export check and the published repository's unit and web docs lanes)
- 2026-12-07: References reworded for the public tree (no change to the decision).
