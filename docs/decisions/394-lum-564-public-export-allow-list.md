# ADR-394: The public export stops on anything nobody marked public

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-564
**Amends:** none; extends ADR 313

## Context
The public export removed the paths on a list and published the rest. A new directory that nobody had listed would have been published, and a release cannot be taken back.

## Decision
The export publishes only what is marked public in the folders it guards.

- A list names every directory and loose file that ships from the repository root and the folders that hold separate components. Anything else there stops the export.
- At any depth, the export also stops on a licence outside a short open-source list, a proprietary notice at the top of a file, or a licence file nobody has listed.
- Building the export and checking it use the same function. A refused build is deleted.

## Alternatives considered
- **Only listing what must not ship:** not chosen; it depends on someone remembering each new path.

## Consequences
**Easier:** forgetting to classify a new component stops a release instead of publishing it.
**Harder:** a new file or folder directly in a guarded place, such as a new Core module, needs one line in a list, and the export tests fail until it has one.
**Future work must know:** a new directory deeper than a guarded folder is not detected.

## Revisit conditions
- Code that must not ship turns up below a guarded folder.
- A component under another open-source licence is added.

## Tracker linkage
- LUM-564.

## Testing retrospective
- The export script tests plant unlisted directories, files and licences. The full release-candidate check was not run for this change.

## Status history
- 2026-12-23: Finalised by retrospective, after the code was merged. There was no written plan.

## Amendments

* **2026-12-23:** The proprietary-notice check reads the top of code and config files; Markdown files are not checked.
