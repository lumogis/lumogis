# ADR-400: The inbox clean-up asks before it changes the mailbox

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** Thomas, in a design conversation on 2026-12-23
**Finalised by:** verification 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-1144
**Amends:** ADR-183 (what a clean-up may do on its own, and what the standing label option covers), ADR-399 (labels now wait for approval too)

## Context
A clean-up put labels on mail while it was still reading, before anyone had seen the result. Mail Lumogis already knew kept the category of the day it arrived, whatever rules and labels had been added since. The page showed only numbers, and switching on the same sorting for new mail was a separate step with its own choices.

## Decision
- **Reading writes nothing to the mailbox.** A clean-up reads, sorts and proposes. Labels and moves start only after Apply, and only for the categories and operations that were ticked. This holds for every provider.
- **Today's rules and labels count for all mail.** Known mail gets the same fresh look as new mail: the person's rules, the built-in rules, then the model on this computer. Without an answer it keeps its category. Lumogis's own category changes with Apply, not before.
- **Each mail says why it is in its line,** and the lines can be opened.
- **One checkbox does the same with new mail from then on.** It adds exactly the approved choices to the standing ones and never removes any. A category that is added this way starts at that moment, so older mail nobody approved stays where it is.
- **The standing sorting keeps out of a clean-up.** It leaves mail alone that is in a clean-up, also afterwards, and mail that was taken back, which is recognised by its Message-ID because an undone move gives it a new number. "Apply to existing mail" is the person's way to have such mail sorted again; it counts for labels and folders separately.
- **A clean-up always ends.** Each operation has three tries per mail. When a whole check achieves nothing, every waiting mail loses a try. The page says how many mails could not be changed.

## Alternatives considered
- **Keep labelling at once, because labels are harmless:** not chosen; a wrong label on hundreds of mails is work to undo, and the person asked to be asked.
- **Only new mail gets today's rules:** not chosen; tidying old mail is what the clean-up is for.
- **Replacing the standing choices with those of the clean-up:** not chosen; ticking a box here would switch off something elsewhere.
- **Bringing a replaced label back on undo:** not chosen; it needs a chain of records for a rare case.

## Consequences
**Easier:** the result can be read before it counts, and new mail follows without a second set-up.
**Harder:** known mail that no rule fits costs one model call per clean-up, so a large range takes longer to read.
**Future work must know:** an item is written together with its mail; anything that slips between the two gives the standing sorting a chance to act first. Code that labels or moves mail by itself must use the same two exclusions.

## Revisit conditions
- The four categories with several labels per mail (LUM-1146) replace the list of labelled categories.
- Moving single mails (LUM-1147) needs the same approval and undo.

## Tracker linkage
- LUM-1144. Features: LUM-645, LUM-646. Next: LUM-1146, LUM-1147, LUM-1145.

## Testing retrospective
- Service, route and web tests, and a fully migrated Postgres for reading, applying, the standing sorting, undo and the migration.
- Not tried against a real mail server. The browser tests with a mocked server need a running Lumogis.

## Status history
- 2026-12-23: Finalised by verification.
- 2026-12-24: Amended by ADR-405: a mail the person moved leaves an open clean-up, and a clean-up proposes the place the person chose.
