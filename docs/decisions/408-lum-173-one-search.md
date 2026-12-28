# ADR-408: One search — a group per kind, filters by kind and project, documents by name and content

**Status:** Finalised
**Created:** 2026-12-24
**Last updated:** 2026-12-24
**Decided by:** planning and plan review (claude-opus-5-6), with a critique by claude-sonnet-5-6
**Finalised by:** verification 2026-12-24 (claude-opus-5-6)
**Linear:** LUM-173
**Amends:** ADR 333 (a file name counted only when no document text matched) and ADR 350 (the Search page no longer calls memory search)
**Extends:** ADR 348 and ADR 356

## Context

The owner could not find things again. A CV uploaded in a job-hunt project should be found later, in any other chat, when they search for it. Search should be specific to a project or to a kind of thing, and also work across everything.

Three things stood in the way. A document's name counted only when nothing at all matched by content, so "CV" could miss `CV.pdf`, and names counted for nothing while the search model loaded. The Search page had groups for text passages, chats, notes and entries, but none for projects or email, no filters, and its document results opened nothing. A file attached in a project's chat could not be traced back to that project.

## Decision

1. **One group per kind, never one ranked list.** The Search page has Documents, Chats, Notes, Projects, Entries and Email, each with its own request, its own failure line and its own order. Scores of different kinds cannot be compared (ADR 333, ADR 348).
2. **Two filters, kept in the address:** the kind of thing and the project. A project narrows the page to documents and chats, the only kinds that can belong to one. Every result is a link to its item; an email opens the Email page's search on the same words, because a single message has no page.
3. **Documents have their own search**, `GET /api/v1/documents/search`, with one row per document. Names that hold every word come first, then at most two names with some of the words, then content matches in the search's order. Without the search model or the vector store it still answers by name and says so.
4. **One rule decides whether a name matches** (`services/document_names.py`), for this search, the Library's search box and the chat tool. It reads the name people see, never the folder or the storage id. A word of three or more characters matches anywhere in the name; a shorter one at the start or end of a word, or in capitals inside it, so "cv" finds `ThomasCV2026.pdf` and not `McVeigh.pdf`. Ranking happens in SQL before the limit.
5. **A project's documents** are its project files and the files the reader attached in their **own** chats of that project. Other members' chats, and the files in them, are never part of it. A project the reader cannot see answers 404, like one that does not exist.
6. **A chat reaches a file from another project only when asked.** The `search_files` tool returns up to two documents by name, with their opening text (3,000 characters for a first match on every word, otherwise 500), because `read_file` cannot open uploads. The name is scanned and wrapped with the text, since for an email attachment it is the sender's words. What a chat recalls unasked does not change, and neither does the memory boundary of ADR 356.
7. **Entries are also found by their other names.** The Library pages past 50 documents and filters on the server.

## Alternatives Considered

- One ranked list across all kinds: scores are not comparable, and one slow or failing source would hold up the rest.
- One route that answers for every kind: it repeats rules each kind already has, and the page could not show one group's failure on its own.
- Adding the document id and names to `/memory/search`: it answers with passages, and the desktop overlay depends on its shape.
- Writing the project id into each document's vectors: a second source of truth for a privacy rule, rewritten on every move.
- An index for names (trigram or full text): a household library is thousands of rows; matching 10,000 names takes about 80 ms. A migration was not worth it.
- Letting project files flow into other chats unasked: not what was asked for, and it would weaken the project as a boundary.

## Consequences

- Easier: a new kind is one group and one filter entry. Isolation reuses the visibility rules; a passage without a visible document row is dropped, so a stale vector never shows.
- Harder: the Search page sends one request per visible group. Name matching reads every document row the member can see.
- A name in capitals throughout, such as `MCVEIGH.PDF`, matches "cv".
- A file attached to a chat whose text was never read has no Library row and is not found.
- The tool depends on the model choosing to search. A model without tools does not look a file up by its name. (Since ADR 409 Lumogis does that itself for a local model without tools.)
- A photo attached in a chat keeps its label for every member who can open it, so its text stays with a local model under Auto also after it was shared. Before, only the owner's searches knew it was a photo.
- The searched words are in the web server's access log, as for every other search route.

## Revisit conditions

- A library grows so large that searching names takes over 200 ms: add an index on the name.
- Notes or entries can belong to a project: they join the project filter.
- An email message gets a page of its own: results open it directly.

## Status history

- 2026-12-24: Decided in planning; revised in plan review (names ranked before the limit, labels read only the reader's own chats, the file name inside the scanned text)
- 2026-12-24: Finalised by verification — implementation confirmed the decision; code review added the capitals rule, composed accents, the shorter text for weak name matches, and the photo label for shared photos
