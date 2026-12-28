# ADR-350: Search results name documents cleanly and show a plain-text excerpt from Core

**Status:** Finalised
**Created:** 2026-12-15
**Last updated:** 2026-12-15
**Decided by:** exploration (claude-opus-5-5); revised in plan review (round 1)
**Finalised by:** verification 2026-12-15 (claude-opus-5-5)

## Context

A memory search result in Lumogis Web showed the stored upload name, with its 32-character file id, as its title. Its excerpt was up to 2,000 characters of raw Markdown. The file id is a Core storage detail: Core stores every upload as `{file_id}_{name}`. Yet three client-side copies of a rule to hide it had grown up, while the desktop search client still showed it. The Chats group on the same Search page already showed a short plain-text window around the searched words, with the words marked, so the page disagreed with itself. Two smaller gaps came out of the same audit: a few controls under 44 px on a phone, and a type-scale report that compared pixel sizes against a pixel list while the app's root font size is 15 px.

## Decision

Core hides the upload file id in its one display-name helper, for member uploads only, so search, the Library and "attach from Library" all name a document the same way. Each search hit gains two optional fields: `excerpt`, a plain-text window around the searched words, and `highlights`, the spans to mark. Both come from the excerpt function that chat search already uses. Because people search their memories with questions, not keywords, the words to find and mark are the question's content words: punctuation never joins a word, and stop words and words under three letters are dropped (the same rule chat attachments already used, now shared). Marks fall only at the start of a word, so "the" inside "weather" is never marked; chat search keeps its own matching. The filename fallback, used when nothing matches by meaning, names files the same way. `snippet` keeps its old meaning. Lumogis Web shows the excerpt in at most three lines, with a Show more button, shown only when there is more to read, that reveals the full passage formatted rather than raw. Controls under 44 px are fixed one by one with the coarse-pointer sizing pattern and asserted by name in the page sweep. Inline links in a sentence are exempt. The type-scale report builds its scale from the page's live root size and compares with a small tolerance. Body text is set on the root only, so it is 15 px as designed rather than 14.06 px.

## Alternatives Considered

- Strip the name and the Markdown in the web client only: a fourth copy of the rule, an excerpt that often misses the searched word, and the desktop client stays raw.
- Clean the title in Core, strip the snippet in the client: still no window around the match and no marks.
- Change `snippet` itself to plain text: breaks existing clients, and loses the tail of long passages.
- Enlarge every link and button on a coarse pointer with one global rule: inflates inline links in prose and changes every page at once.
- Keep a hand-written pixel list for the type scale: breaks again on the next root change.

## Consequences

- Clients can treat a hit's `title` as ready to show. The client-side prefix strippers become a fallback for older servers.
- The search API change is additive (two optional fields), so older clients keep working.
- The Library API's `display_name` for uploads loses the file id. The web Library already showed it that way, so members see no change.
- The type-scale report now lists real off-scale sizes, such as fixed-pixel labels. Each is either fixed or kept on a short, named list with a reason.
- Two uploads with the same name, which used to differ by their file id, now look the same in search results, entry mentions and attach-from-Library. Accepted: the id was never meant to be read, and the Library already showed names this way.
- The file id stays in raw paths on purpose (a hit's `id`, a document's `file_path`, citations); only names lose it.
- Show more renders the passage's links as live links, as chat answers already do when they quote the same documents; the passage is the household's own document. They open in a new tab with no referrer, and nothing is fetched until a member clicks.
- Plain body text grows from 14.06 px to 15 px across the app.
- Future: a result that opens its document, and the desktop client using `excerpt`, build on these fields.

## Revisit conditions

- If uploads stop using the `{file_id}_{name}` storage pattern (for example a stored original name column), drop the strip and read the stored name.
- If search moves to a ranked full-text engine that returns its own highlighted fragments, use those instead of the chat excerpt function.
- If unprefixed CSS `line-clamp` becomes Baseline, nothing changes; the Tailwind utility keeps working either way.
- If the app's root font size changes again, the report needs no edit; if a second root is introduced (per-page scaling), revisit the scale derivation.

## Status history
- 2026-12-15: Draft created in exploration
- 2026-12-15: Revised during plan review, round 1 — search words are the question's content words with word-start marks (questions with punctuation found nothing to mark); the filename fallback also drops the id; Show more appears only when there is more to read; consequences added for same-name uploads, raw paths, links in passages and the body text size
- 2026-12-15: Finalised by verification — implementation confirmed the decision. One detail added in implementation: when a long passage is cut before the searched word, the cut moves to the next word boundary, so the cut tail of a word is never taken for a word start.
