# ADR-407: Checks that decide about a merge run on GitHub's machines, and `latest` follows releases

**Status:** Finalised
**Created:** 2026-12-24
**Last updated:** 2026-12-24
**Decided by:** planning and two plan reviews; Thomas chose on 2026-12-24 to prepare development in the public repository
**Finalised by:** verification 2026-12-24 (claude-opus-5-6)
**Linear:** LUM-1153
**Amends:** ADR-037, ADR-261 and ADR-262 (`latest`), ADR-284 (the full browser suite may run in shards)

## Context
Pull requests into the public repository are to be merged there. Code from outside then runs in the workflows, and the tests must decide about a merge without a runner of our own. A push to `main` published the `latest` images, which was fine while `main` moved only with a release.

## Decision
- **The runner is a repository variable.** Every job of CI, the browser suite and the image rehearsals runs on `fromJSON(vars.CI_RUNNER || '"ubuntu-latest"')`. A repository with a runner of its own names it there. Without the variable a job runs on GitHub's machines, never the reverse. A pull request from a fork starts the browser stack only on GitHub's machines.
- **One result per workflow.** `ci-ok` and `e2e-ok` run last, always, and fail unless every job they name succeeded. A test compares the names with the jobs. GitHub counts a skipped job as passed, so `changelog` and `guard` are never skipped on a pull request either.
- **Path gates can't be fooled by a rename.** They list the old and the new path of a moved file, and fail when git fails.
- **The full browser suite runs in three shards on GitHub's machines**, each with its own stack. Our own runner takes it whole.
- **The checks on the tree itself ship** as `scripts/check_public_tree.py`: licences, listed folders, runner names, links. Anyone can run them.
- **An intended breaking API change** is let through by the label `api-change-ok`, which only a maintainer can set.
- **`latest` moves with a release**, by digest and after the release smoke, together with `release` and `X.Y`. A push to `main` publishes `main`.

## Alternatives Considered
- **Our own runner for the public repository:** code from any fork would run on a machine at home.
- **Every job as a required check:** the list in the settings would have to follow each change of the workflows.
- **Only required checks and no last job:** a job skipped because an earlier one failed would count as passed.

## Consequences
- A pull request brings its own workflow files and path gates, so changes under `.github/` are read before approving.
- A new job must be added to `ci-ok`; the test says so.
- Whoever followed `latest` for the head of `main` sets `LUMOGIS_VERSION=main`.

## Status history
- 2026-12-24: Finalised by verification
