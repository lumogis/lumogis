# ADR-353: Extraction treats a known name as the same entry, and keeps calendar words out

**Status:** Finalised
**Created:** 2026-12-16
**Last updated:** 2026-12-16
**Decided by:** exploration (claude-opus-5-5); revised in plan review (round 1)
**Finalised by:** verification 2026-12-16 (claude-opus-5-5)
**Linear:** LUM-1007

## Context

"What Lumogis knows" filled with junk on a fresh install with five household PDFs: the same person twice, an other name "null", and months and a school term as entries. A first impression of this page decides whether a household trusts it.

Three facts shaped the options:

- Extraction finds the member's existing entry by exact name or other name, then decided "same or new" by how many of the model's free-text context tags the two shared: none meant a new entry, one meant a new entry plus an admin review row. The same person in an insurance letter and a school letter shares no tags, so every new kind of document could add a twin. ADR 269 already noted this and called same-name, same-kind duplicates "the mess merge has to clean up".
- The quality gate scores names only, and a bare month scores as a good entry. The stop list could block it, but every install keeps its own copy of the stop list, seeded once at first start, so new shipped words never reach an existing install, and an admin can edit them away.
- Since the tag rule was written, members have gained merge with undo (ADR 270), kind correction (ADR 269), "names Lumogis won't learn" (ADR 272) and split (ADR 344). The rare homonym can now be fixed by the member.

The null other name was fixed earlier (empty words such as "null" and "None" are never stored as names) and needed only a test value added.

## Decision

A mention whose name or other name matches one of the member's entries is that entry, for every writer: document reads, notes, chat summaries and the AI-app tools alike. The existing lookup and its order (exact canonical name first, then more mentions, then id) pick the entry, and the mention is merged into it whatever the context tags are. Context tags are descriptive only. Lumogis no longer creates an "ambiguous" second entry or an admin review row from a read; duplicate finding still proposes near-matches.

- **Explicit additions.** An AI app that adds an entry with a name the member already has adds to that entry, which keeps its stored kind, and the reply names that kind. An explicit kind still wins for a name the member does not have yet. A blank name is refused as invalid input. This amends ADR 269, whose Consequences said a re-read sharing no context could still add a same-name entry, and whose "explicit kinds win" now applies to new names only.
- **No chaining.** A mention that matched only through one of the entry's other names adds none of its own other names, so one person's full name is never written onto another person's entry through a shared first name.
- **Bounded growth.** A merge adds other names only up to the member-edit limit (50) and context tags only up to 20; stored values are never trimmed.
- **Normalised names.** Names and other names are normalised (NFC, collapsed whitespace including no-break spaces) before matching, on every write path.
- **Calendar words.** The extraction quality gate discards any entity whose whole name is a calendar expression (a month or its abbreviation, with or without a day or year, a weekday, a season, a school term or semester phrase, a quarter, a date-shaped string, a school year or a relative date), in English and German, as a fixed rule in code that is not part of the editable stop list. Other names that are calendar expressions are dropped from kept entities. A bare month, season or word that is also a given name or surname (such as May, June, March, Summer, Herbst) is kept when the model calls it a person. The same rule skips a relation that a saved memory would link to a new date "entry"; an entry the member already has is still used. Explicit additions through the tools skip the rule.

## Alternatives Considered

- **Merge only when the kind also matches:** small local models give one thing different kinds in different documents, so this trades one kind of twin for another, and it conflicts with matching by name whatever the kind (ADR 269).
- **A smarter gate (context embeddings, or one shared tag):** a tuned threshold in the write path with no data to tune it, to solve what split already lets the member solve.
- **Leave it to duplicate finding or manual merge:** duplicate finding does not run when the graph is off, merges automatically only entries with two mentions each, and shows its review list to the admin only.
- **Add calendar words to the shipped stop list:** never reaches an install that already has its own copy, and an admin can remove the lines.
- **A date-parsing library:** a new dependency that its own documentation warns returns false positives, and it reads real names such as "Mai" or "Mars" as dates.
- **A second local NER model with a date label:** hundreds of megabytes and a second pipeline for a word list.
- **Telling the model not to list dates:** not deterministic; at most a complement, and it would move the extraction benchmark baseline.

## Consequences

- **Easier:** one person seen through many kinds of household document is one entry from the first read; a split (ADR 344) stays put on re-reads, because a new mention goes to the entry with that exact name instead of possibly a third one; the calendar rule ships with each release and applies to every install.
- **Harder:** two different people with the same full name in one member's data become one entry until the member splits it. Context tags no longer carry identity; they stay descriptive. A model that gives two people the same bare other name (two members of the "Becker" family both called "Becker") sends a later bare "Becker" mention to whichever entry the lookup order picks; this was seen once in three live runs and is the kind-blind, name-only merge this decision accepts.
- **Changed:** extraction stops adding "ambiguous" rows to the admin review queue; the queue now holds duplicate finding's candidates only (rows written before stay until decided). An explicit addition of a known name no longer creates a second entry of the asked kind; the member splits if two things really share a name.
- **Residuals:** a household member known only by a month name and not called a person by the model is not learned from documents (the member can still add them); bare quarter labels and bare years ("Q3", "1984") are dropped even when they name a car model or a book; a mention that matched the entry's own name can still bring another person's full name as an other name when the member has no entry with that name; two merges of one entry at the same moment can each lose the other's new other names until the next mention; calendar words in other languages and holiday names still pass; entries already duplicated stay until the member merges them; an entry stored before this change with a no-break space or decomposed characters in its name no longer matches the normalised incoming name; two writers that read the same new name at the same moment (a document and a note) can still create two entries, as before.
- **Future work must know:** any change to extraction's entry lookup keeps the deterministic order (ADR 344). Any change to alias merging keeps the no-chaining rule. Dates that matter belong on evidence or edges (the temporal graph), not as entries.

## Revisit conditions

- Members split entries that the one-entry rule joined (each split is recorded as a known-distinct pair, so the count is measurable), or report wrongly joined people, more than once a release: consider merging on name plus a context signal, measured on real data.
- The default local model changes to one that types reliably (LUM-1085): reconsider merging on name and kind.
- A member report or the release smoke shows calendar words in another language, or holiday names, as entries: extend the word lists.
- A concurrent-writer twin is seen in practice: add a per-name lock around lookup and insert.

## Status history
- 2026-12-16: Draft created in exploration
- 2026-12-16: Revised during plan review, round 1 — the one-entry rule covers every writer, including explicit additions (amends ADR 269), which now return the stored kind; added the no-chaining rule, merge caps, normalisation on every write path, the wider list of name-like words, the relation-endpoint check, the accepted false drops, and a measurable revisit signal (split count)
- 2026-12-16: Finalised by verification — implementation confirmed the decision. Details added in implementation and verification: date-shaped strings match only real month and day numbers and 19xx/20xx years, so codes such as "4711-2" or "10.0.100" are kept; an AI-app addition with a blank name is refused as invalid input instead of failing after the write. A live run of the default local model over five household PDFs (three runs) gave no twins, no empty other names and no date entries.
