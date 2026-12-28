# ADR-405: A moved mail is a step that can be undone, and a rule needs a yes

**Status:** Finalised
**Created:** 2026-12-24
**Last updated:** 2026-12-24
**Decided by:** Thomas, in a design conversation on 2026-12-23
**Finalised by:** verification 2026-12-24 (claude-opus-5-6)
**Linear:** LUM-1147
**Amends:** ADR-183 (what the undo record covers, a mail that comes back keeps its entry), ADR-400 (a clean-up leaves mail the person moved where they put it), ADR-402 (a move by the person comes before every other decision; clicking a rule on and off)

## Context
Mail was sorted into categories, but a mail in the wrong place could only be put right with a rule. Undo existed for a whole clean-up or a whole mailbox, not for one mail or one day. A mail that an undo brought back to the inbox got a new number there and showed up twice in Lumogis.

## Decision
- **Every change is a step.** One row for each move by the person, each list of older mail they approved, each day of automatic filing per category, and each move noticed in their own mail app. "Recently sorted" is the list of these rows, kept for 30 days.
- **The category changes at once, the mailbox follows in the mail check,** which a move starts right away. The mail check stays the only part that moves mail between folders on its own, so no locking was needed.
- **Doing and undoing are one operation:** give this mail these labels and this place. Each step keeps the state from before and the state wanted. A later move of the same mail wins over the undo of an earlier one.
- **What is filed stays filed; what isn't is filed only where the person's own checkboxes say so.** Mail moved to People goes back to the inbox if Lumogis had filed it.
- **A move never makes a rule and never moves older mail by itself.** Lumogis asks, for the address or for everyone at the company. The older mail comes as a ticked list, only mail still in the inbox. A rule for an address comes before one for a company, and both before the others.
- **Mail the person moved is marked as theirs.** Clean-ups and "sort old mail again" leave it there.
- **Moves in the person's own mail app count.** Each mail check looks at what is new in the folders Lumogis knows. The category follows, the mailbox is left alone, and Lumogis asks once per sender and place whether to always do that. These steps have no undo, because Lumogis changed nothing in the mailbox.
- **A mail that comes back is the same mail** if Message-ID and sender match and it is gone from where it was. Its entry gets the new address; `signal_id` stays.

## Alternatives considered
- **Moving in the mailbox during the click:** not chosen; a second writer needs locking, for a gain of seconds.
- **Making a rule from repeated moves:** not chosen; a rule should come only from a yes.
- **An undo built from the record of mailbox operations alone:** not chosen; it doesn't know the category or labels from before, nor moves that changed nothing in the mailbox.
- **A list of public suffixes to find the company behind a subdomain:** not chosen; one more dependency for a rare case.
- **Exporting the steps:** not chosen; they live 30 days and name this installation's rows.

## Consequences
**Easier:** a wrong place is put right with one click, and the reason to trust automatic sorting is one page with Undo.
**Harder:** where a mail is now has three sources: the target of its active record, the folder the person chose in their own app (`signals.own_folder`), else the inbox.
**Future work must know:**
- The address of an email (`signals.url`) can change. `signal_id` is the lasting key.
- Gmail doesn't list the label of the folder that is open. That label is never put on, taken off or noted as Lumogis's; only a move changes it.
- On Gmail a labelled mail the person archived looks like one that Lumogis had moved. Such mail isn't recorded as moved, so a folder move cut off at that very moment has no undo.
- An imported record of sorting is taken only for a mailbox of the member it is imported for.
- Undo of a clean-up still brings back everything it filed, also mail moved since.

## Revisit conditions
- A real mail provider shows a moved mail differently from what the tests assume.
- People ask to undo steps older than 30 days.

## Tracker linkage
- LUM-1147. Before: LUM-1144, LUM-1146. Next: LUM-1145 (rules in own words, suggested labels).

## Testing retrospective
- Service, route and web tests, and a fully migrated Postgres with a small mail server that can act like Gmail: every kind of move and its undo, work cut off halfway, two mails with one Message-ID, moves in another mail app, import and export.
- The first version of that mail server dropped the folder's label when a mail went back to the inbox, which Gmail's own app doesn't do. A review found the fault behind it; the test now does it Gmail's way.
- The browser test ran against a built web app with a stand-in for the server. Not tried against a real mail provider.

## Status history
- 2026-12-24: Finalised by verification.
