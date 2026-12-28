# ADR-420: The duplicate search uses a plain name rule and only asks

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning (claude-opus-5-6); revised in plan review
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Amends:** [ADR 352](352-lum-985-kg-quality-convergence.md) (automatic merges in Core's run, vector-assisted search), [ADR 264](264-lum-938-graph-dedup-scope-filter.md) (the filter on the vector search, which is gone), [ADR 011](011-lumogis-graph-service-extraction.md) (Splink and DuckDB as dependencies)

**Linear:** LUM-1181

## Context
The weekly duplicate search was built on Splink. It never ran: the call was wrong since April, the error was logged, and a similarity score took over. In an invented household of 37 entries it asked 23 questions, three of them real, and added the open ones again every week. With the graph off nothing ran by itself, although the page said so.

## Decision
- **A rule instead of a score.** Two entries are asked about when their names have the same words, sound the same, or differ by one typing mistake, or when one is another name of the other. Numbers must be equal. In a person's first name one letter makes another person, unless it sounds the same.
- **It only asks.** The search never merges by itself, in any mode.
- **A pair is asked once.** A unique index keeps it so. "Different" stays remembered.
- **A failed search shows** on the admin page. There is no second matcher to fall back to.
- **The weekly check runs in every mode:** in Core with the graph off, in the graph service with it on. "Run now" is sent to the one that runs it.
- **Splink, DuckDB and the vector search leave** both images.

## Alternatives considered
- **Repairing Splink:** not chosen; it needs a rewrite and learns from more entries than a household has.
- **Tuning the score:** not chosen; "Paul/Paula Smith" scored higher than "Sara/Sarah Lind", so no threshold separates them.
- **Merging identical names without a question:** not chosen; it is rare, and a wrong merge costs more than a click.

## Consequences
**Easier:** few questions, each understandable; the rule is tested on plain lists of names; smaller images.
**Harder:** nicknames and translations (Tom/Thomas, Mum/Mutter) are not found; members merge those by hand.
**After the update:** the questions that were waiting are removed, because most of them were wrong, and the first check asks the real ones again. Answers given with "Different" stay.

## Revisit conditions
- People report real duplicates the rule misses, or questions it shouldn't ask: extend the lists in the tests first.
- Members get their own page for duplicates.

## Status history
- 2026-12-25: Draft created in planning.
- 2026-12-25: Revised during plan review, round 1 — ordinary one-word entries are compared more strictly; record 264 is amended too.
- 2026-12-25: Revised during implementation: names over 200 characters are compared without the typing-mistake rule, so that a very long name can't use up the memory.
- 2026-12-25: Finalised by verification: implementation confirmed the decision.
