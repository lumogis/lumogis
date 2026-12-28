# ADR-402: Mail sits in four categories, with labels inside them

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** Thomas, in a design conversation on 2026-12-23
**Finalised by:** verification 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-1146
**Amends:** ADR-183 (folder names, what is filed without asking and when), ADR-400 (a clean-up can wait up to seven days for a folder answer; the time a choice needs is set by its category)

## Context
Mail had one flat list of labels, some of them kinds of mail (promotions, family) and some topics (school, bills). Folders sat under a `Lumogis` folder of their own. Filing was one switch with a list of labels, and mail left the inbox as soon as it was sorted, also when somebody still had to act on it.

## Decision
- **Every mail is in one of People, Admin, Updates or Offers.** Labels live inside a category. A mail has one main label, which decides its folder, and any number of further ones. A person can add categories, but the four are meant to be enough.
- **Admin is any dealing with an organisation about your own affairs,** conversations included. People is for private contacts, for people you know, and for mail Lumogis isn't sure about.
- **Stored slugs stay.** `signals.category` still holds one slug, the main label or the category itself. `family_personal` is shown as People and `promotional_bulk` as Offers.
- **The order of decisions is one function:** the person's rules, someone they know, the model on this computer, the built-in patterns. "Someone they know" is a tracked person or a private mail address they have written to from Lumogis; a named person at a company stays in Admin.
- **The model gets two short questions in plain text,** the category and then the label, each with a line on what belongs there. It sees the sender. Mail still never goes to an online model.
- **Filing is one checkbox per category, and the category decides when.** Updates and Offers go at once, everything else when it is marked Done, People never.
- **Folders are named after the category and label,** without a folder above them. Lumogis remembers the folders it made. It asks once before it uses one that was there already or when the server refuses a name; until then that mail stays in the inbox. Renaming a label doesn't rename its folder.
- **Mail in the old folders moves only after a yes.** Undo still brings it back to the inbox.

## Alternatives considered
- **A flat list with new names:** not chosen; the small model sorted 34 of 60 test mails correctly from one list and 48 when asked for the category alone.
- **Asking for a JSON answer:** not chosen; it got 30 of 60.
- **Rewriting the stored slugs:** not chosen; it would touch rules, records and choices without a gain for the person.
- **A setting for when each category is filed:** not chosen; two fixed behaviours are easier to understand.
- **Renaming folders together with labels:** not chosen; it would surprise people in their other mail apps.

## Consequences
**Easier:** a few clear places for mail, folders where people expect them, and paperwork that stays visible until it is done.
**Harder:** a label in Admin that was filed at once before now waits for Done, and paperless rules on the old folders need the new names. Newsletters need the model too, so a clean-up reads for at most ten minutes per mail check.
**Future work must know:** compare categories through `email_taxonomy.category_of`; a plain slug in a standing choice means exactly that slug, `admin/*` the whole category. An undo record lists what Lumogis really added, so undo leaves a person's own labels on. On Gmail a label written just before a failed database write can't be told apart from the person's own and stays on after undo.

## Revisit conditions
- Gmail or another provider refuses one of the four names.
- A better default model makes one question enough.

## Tracker linkage
- LUM-1146. Before: LUM-1144. Next: LUM-1147 (moving single mails and learning from it), LUM-1145 (rules in own words).

## Testing retrospective
- 60 made-up mails with the default 3B model: 52 in the right category, no People or Admin mail in Updates or Offers. The label inside Admin was right for 17 of 26; most misses gave a label to mail that needed none.
- Service, route and web tests, and a fully migrated Postgres with a small mail server for filing, questions, clean-ups, old folders and undo.
- Not tried against a real mail provider. The browser tests need a running Lumogis.

## Status history
- 2026-12-23: Finalised by verification.
- 2026-12-24: Amended by ADR-405: a move by the person comes before every other decision about a mail.
- 2026-12-24: Amended by ADR-406: six household topics are further answers in the label question for Admin.
