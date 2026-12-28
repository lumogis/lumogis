# ADR-333: The Search page also finds notes

**Status:** Finalised
**Created:** 2026-12-10
**Last updated:** 2026-12-10
**Decided by:** Thomas (2026-12-10), after an exploration (claude-opus-5-5); confirmed by planning, plan review (two critique rounds) and implementation
**Finalised by:** verification 2026-12-10 (claude-opus-5-5)

**Amends:** [ADR 327](327-lum-977-checklists-pinning-notes-search.md) (the last sentence of decision 4)

**Linear:** LUM-977

## Context

[ADR 327](327-lum-977-checklists-pinning-notes-search.md) gave notes their own search: `GET /api/v1/captures?q=` (the caller's own notes, part of a word, any case, 2 to 200 characters, unranked) and a search box on the Notes page that keeps its words in the URL. Its decision 4 ended: "The Search page stays a document search; its help text now says so and points to this box." It rejected waiting for the Search page to group notes, because that work "later reuses the same server query".

Members look for a note on the page called Search. Notes already go into chat recall, but the Search page found only documents and entries, and its help sent people to a second search box.

## Decision

1. **The Search page shows a Notes group, apart from the documents.** It sits beside the document results, above the entries; on a phone the order is documents, notes, entries. Notes are never ranked with documents: they come from a different query, so a score next to a document score would mean nothing.
2. **It is the Notes page's search, reused.** The group calls `GET /api/v1/captures?q=` with the same words, the same rules for valid words (2 to 200 characters after trimming) and the same query cache, so the Notes page opens instantly on the same results. No server change.
3. **The top five matches, then Show all in Notes.** Each match opens its note. **Show all in Notes** opens `/capture?q=<words>`, which lists every match with the Notes page's pins, marks and paging.
4. **The same rules as the Notes page.** This device's notes are merged as on the Notes page: an unsent edit shows its own words, never the server's first ([ADR 326](326-lum-977-notes-page-device-first-editor.md)), and nothing is drawn until this device's notes have been read. Offline, only this device's notes are searched and the group says "Searching notes on this device only." When the notes search fails, the group says "Notes couldn't be searched right now." with **Try again**, and still lists this device's matches; documents and entries are not affected. One letter does not search notes. Both pages derive what they show from one function, so the rules cannot drift apart.
5. **The Search page keeps its words in the URL** (`/search?q=…`, replaced, not pushed), so Back from an opened note returns to the same results, as on the Notes page.
6. **The help text changes** to: "Search finds words and meaning in your documents, and words in your own notes. Show all in Notes lists every matching note."

This supersedes the last sentence of ADR 327 decision 4. The rest of ADR 327 stands.

## Alternatives Considered

- **Mix notes into the document ranking:** rejected. The scores are not comparable, and a short note would be buried under long documents, or would bury them.
- **Notes found by meaning, ranked with documents:** notes are already embedded for chat recall, so this is possible, but it needs a ranking design shared with documents, sessions and entries. It belongs to the unified search page (LUM-173), which should reuse this Notes group rather than redesign it.
- **Leave Search as documents and entries:** coherent with ADR 327, but members look for notes on the page called Search, and the help text had to explain the gap.
- **Show all only when there are more than five matches:** rejected. A link whose presence depends on a count the member cannot see is harder to learn, and the Notes page offers more than the list (pins, marks, the editor's Back to that list).

## Consequences

- One extra request per search of two letters or more, answered from the same cache as the Notes page (p95 58 ms at 5,000 notes, ADR 327).
- The Search page's words now appear in the address bar, browser history and the reverse proxy's access log, as the Notes page's already did. They stay on the household's own server.
- The matched words are not highlighted and may sit deeper in the note than the row shows, as on the Notes page, where results are unranked and unhighlighted.
- Owner-only results are enforced by the server (ADR 327); the browser tests mock the answer and cover only what the page does with it.
