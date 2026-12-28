# ADR-348: Search your chats from the Search page and the chat drawer

**Status:** Finalised
**Created:** 2026-12-15
**Last updated:** 2026-12-15
**Decided by:** exploration (claude-opus-5-5); revised in plan review (rounds 1 and 2)
**Finalised by:** verification 2026-12-15 (claude-opus-5-5)

## Context

Chats are saved on the server (ADR 281), but nothing could search them. The Search page finds documents, notes (ADR 333, in their own group) and entries; the chat drawer's search button only opened the Search page. Members remember a conversation, not which chat it was in.

Four things shaped the choice. Another member's chat must never leak through a result or a snippet. The Search page already shows notes found by part of a word, in any case (ADR 327), so chats should match parts of words in any case too; notes match the whole typed phrase, while chats need every word, because a remembered chat is found by words said apart. Chats hold far more text than notes, so the search has to stay fast for a household with tens of thousands of messages. And a chat is a tree of message versions (ADR 298), so a match can sit in a version that is not the one shown.

## Decision

Lumogis searches chats with a keyword search in Postgres. One trigram index (`pg_trgm`, already installed for email search, ADR 211) covers message text, led by the owner's id (the `btree_gin` extension, also a trusted contrib extension), so a search only ever reads the caller's own rows from it. Titles are short and are checked without an index. The search first checks the member's newest chats one by one and stops when a page is full, then uses the index for the rest: a common word fills the page at once, and a rare word is found through the index. That second step always takes the index: the query planner cannot tell that a word frequent in other members' messages is absent from the caller's, and on some statistics it would otherwise read every member's messages one by one, so the statement runs with sequential scans switched off. The new route `GET /api/v1/conversations/search?q=` returns one result per chat, newest activity first, with a plain-text snippet and highlight offsets. Every word must appear, as part of a word, in any case; the query is 2 to 200 characters. Message text is searched only when at least one word holds three or more letters or digits in a row, because a trigram index cannot serve a pattern without such a run (`50%`, `c++` or `a_b` have none); other queries find chats by title and summary. One search has a two-second budget for all its database work; each member runs one search at a time and at most three run at once. If the first check of the newest chats runs long, the search falls through to the index instead of failing. The migration that adds the index fails closed, like the email search migration (ADR 211): if the database role may not create `btree_gin`, the update stops at that migration with a one-line fix to run, rather than running on without the index for good. A member's own chats are matched on their title, their questions and their answers. Chats other members shared with the household are matched on their shared summary only, through the existing visibility filter, and marked as shared. Message text is only ever read from rows owned by the caller. Temporary chats are never saved, so they are never found. The Search page shows a Chats group beside Notes (top five, then Show all in chats), and the chat drawer gets its own search field. A result opens the chat at the matching message. When the match is in an older version of a message, the chat says so and offers Show that version; opening a result never switches the version by itself.

## Alternatives Considered

- **A stored full-text column (English stemming, prefix matching), as email body search uses:** it rewrites the largest table at upgrade and matches only from the start of a word, which would disagree with the Notes group on the same page.
- **No index, as the notes search started:** chats are much larger than notes, and the index costs only two writes per answer, so waiting saves nothing.
- **A separate search engine (Meilisearch) or a search extension that needs another Postgres image:** a new service or database image, and a second copy of every chat to keep in step with deletion and erasure.
- **Meaning search over the chat summaries:** recent chats have no summary yet and the embedder may be down; keyword search is what this slice needs.
- **Adding `q` to the chat list, or using the document search route:** the list would have to bend its paging, pinned and section rules, and the document search answers "degraded" when the embedder is down.
- **Switching to the matching version when a result is opened:** opening would change the shown version on every device and trigger re-extraction.
- **Leaving the index step's plan to the planner:** measured at verification, a word in half of the other members' messages (none of the caller's) took 1.45 s on 170,900 messages in four of five runs, against about 30 ms through the index.

## Consequences

- Members find a chat by any word they or the assistant wrote, with the embedder and vector store down.
- Search shows no more than the chat list and the chat page already show: other members' chats by their shared summary only.
- One more index on chat messages and about two index writes per answer. The first start after the upgrade builds it before Core serves: measured 21.2 s and 55 MB for 170,900 English-like messages (about 0.1 second per 1,000 messages).
- Measured on a household of four members with 2,000 chats and 40,000 messages each: every search shape answers under 60 ms at the 95th percentile, except a word found only in the caller's older chats (about 220 ms).
- A deleted message leaves dead entries in the index until autovacuum removes them.
- Chats are not ranked by relevance and words are not stemmed ("quoting" does not find "quote").
- The search words travel in the request URL, so they appear in Core's and the proxy's access logs, as for every other Lumogis search; the search code itself does not log them. Responses are not cached.
- Words without three letters or digits in a row (one- or two-letter words, `50%`, `c++`) alone do not search inside messages.
- An install whose database role may not create the `btree_gin` extension must create it once by hand before later updates can apply their migrations.
- Projects (LUM-1040) add a filter to this route rather than building a second search; unified search (LUM-173) reuses the Chats group as it reuses the Notes group.

## Revisit conditions

- The measured p95 for a household with 40,000 messages per member goes over 300 ms.
- Members ask for one- or two-letter searches inside messages.
- Members ask for stemmed or ranked chat results, or chats are to be ranked together with documents (LUM-173).
- Whole chat transcripts become shareable with the household (LUM-594): the household part of the search must then decide whether shared transcripts are searched.

## Status history
- 2026-12-15: Draft created in exploration
- 2026-12-15: Revised during plan review, round 1: a measurement showed one plain trigram index too slow for common and two-letter words (1.4 s), so the index now leads with the owner's id, the search checks the newest chats first, messages need a word of three or more letters, the title index was dropped, and a total time budget was added. The Context sentence that called the Notes rule "every word" was corrected (notes match the whole phrase), as was the logging consequence.
- 2026-12-15: Revised during plan review, round 2: the rule for searching inside messages counts a run of three letters or digits, not three characters (the index splits words at other characters); one search per member at a time beside the three-at-once cap; a slow first check falls through to the index; the migration is stated as failing closed, like the email search migration, with the consequence for installs that cannot create the extension.
- 2026-12-15: Finalised by verification — implementation confirmed the decision. Revised in verification: the index step now always takes the index (sequential scans off for that one statement), because the planner read every member's messages for a word frequent only in other members' chats; the build time and the search times are the implementation's measurements on English-like text.
