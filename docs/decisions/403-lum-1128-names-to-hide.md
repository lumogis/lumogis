# ADR-403: A list of names the household wants hidden, in one stored value

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** planned and built on 2026-12-23 (claude-opus-5-6); merging it waits for Thomas's yes
**Finalised by:** verification 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-1128
**Builds on:** [ADR 389](389-lum-1126-clean-approve-send.md) (clean, approve, send, restore)

## Context

Before a question goes online with names and numbers hidden, Core knows the names of accounts and of people in the knowledge graph. A child without an account, or a nickname, may be missing, and the text cleaner's name rules alone miss some names. Lumogis had no way to add a person by hand.

## Decision

- **One text for the household** in `app_settings` under `hidden_names`: one person per line, other names of the same person after commas, so that they share a label. No table and no migration.
- **A name on more than one line is a person of its own** (compared without case). Two grandmothers who are both "Oma" would otherwise become one person.
- **Every signed-in member** reads and replaces it (`GET`/`PUT /api/v1/hidden-names`), without an approval. Two people saving at once: the last one wins.
- **First among the people.** Core puts the list before the accounts and known people. One of them joins a line only when the line has one of its names written the same way, also when Lumogis knows two names of the line as two people. "Annika" alone does not join a known "Annika Meier", so the card and the guide ask for the full name first: "Annika Meier, Annika, Anni".
- **A list that cannot be read keeps the question home**, like any other failure before the send.
- The names are never logged and write no audit entry.
- The card **Names to hide before a question goes online** in Settings, Privacy, shows to members whose level is Online AI, cleaned.

## Alternatives considered

- **A table with one row per name:** not chosen. A family's list is short, and a table adds a migration, ids and more routes.
- **Entering people in the knowledge graph by hand:** not chosen. It would add entries to What Lumogis knows only to hide a word.

## Consequences

- Names only. A name that is also a word, such as Rose, hides that word too; the member can show it in the preview.
- The list applies only to questions the member checks first. At Online AI allowed, ordinary questions go unchanged.

## Revisit conditions

- Somebody wants to always hide places or other words, or to tap "always hide" in the preview.
- The household stops trusting each other with one shared list.
