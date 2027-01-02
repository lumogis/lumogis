# ADR-430: The family folder is set up in Lumogis Web, and Family is a place in the Library

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** the owner (part 1: folder page, Family tab, save to Family); details in planning and plan review (claude-opus-5-6), with a review by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-893 (part 1 of 2)
**Follows:** ADR 379 (the family folder follows its files)

## Context

ADR 379 made the family folder work in Core, but it could only be set through the interface for programs. A household had no page for it, the Library called shared things "Shared with the household" in one place and something else in another, and an upload could not be put into Family.

## Decision

1. **One page for admins**, Settings, Family folder: choose the folder, keep folders in it to yourself, see who gains access before saving, see how it is doing, check now, stop sharing.
2. **The page always says that the family folder is not in the Lumogis backup**, first and in every state, also when loading fails.
3. **Nothing private becomes shared without a question.** Changing the folder keeps every "only me" folder. A folder that was replaced or has lost its owner needs an answer that names it. Setting one of your own folders apart never shares anything.
4. **"Family" is the one word** for what people here share. The Library has a Family tab, and an upload can go to "Only me" or "Family". Outside the Family tab "Only me" is chosen.
5. **No Family where there is nobody.** Without another person who can see it there is no tab, choice or hint. The page's own shell answer names these people.
6. **A new empty folder is "No files yet"**, not a missing disk.
7. **Nothing stricter between members.** The preview shows counts and names who gains access. There is nothing to type to confirm.

## Alternatives Considered

- The folder browser of the old page: it lists the whole computer, while a family folder must lie in a library folder.
- Typing a path: the folders can be opened.
- A count of newly visible files for each subfolder: built and taken out again. The total for the folder answers the question, and the per-folder number was hard to read.
- Moving a document to Family instead of sharing it: part 2.

## Consequences

- Easier: a household sets this up without help, and sees the same word everywhere.
- "Only me" folders can only be chosen inside the family folder.
- Two folders whose names differ only by a space at the end look the same on the page.
- Notes can't be saved to Family yet: the Web has no control for sharing a note. This belongs to part 2.

## Revisit conditions

- Part 2 replaces the share switch.
- Households ask for the family folder in the backup.

## Status history

- 2026-12-25: Decided in planning; revised in plan review
- 2026-12-25: Finalised by verification. The code review changed how own folders are set apart, the preview's count and what the page shows after a check
