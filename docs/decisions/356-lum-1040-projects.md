# ADR-356: Projects — group chats with their own files, instructions and memory boundary

**Status:** Finalised
**Created:** 2026-12-17
**Last updated:** 2026-12-17
**Decided by:** exploration (claude-opus-5-5); revised in plan review (rounds 1 and 2)
**Finalised by:** verification 2026-12-17 (claude-opus-5-5)
**Linear:** LUM-1040

## Context

Household topics that last weeks (a renovation, a move, a school year) end up as loose chats. Every leading assistant groups chats into projects with their own files and instructions. The owner decided that a project is a memory boundary: a project's chats remember each other through their saved summaries, chats outside the project do not draw on it, and search can cross projects with one button. Chat-summary recall had no conversation filter, chats were always personal, and attaching Library documents to a chat already existed as a live, per-reader read (ADR 291).

## Decision

1. **A `projects` table** (migration 104): owner, name (1–80 characters), instructions (up to 2,000), `scope` personal or shared. One visibility rule reads it everywhere: the owner's own rows **or** the standard visibility filter (`visibility.owned_or_visible_filter`). The owner clause is needed because a shared project is one row with no personal copy, so an owner who cannot see shared items would otherwise lose their own project. Only the owner edits, shares, unshares, deletes, adds or removes files (403 for other members); another member's personal project answers 404, like one that does not exist. There is no admin override. Limits: 100 projects per member (a soft cap), 20 files per project (under a row lock).
2. **A chat points at its project** (`web_conversations.project_id`, `ON DELETE SET NULL`). A new chat is filed on its first turn (`project_id` in the chat request, refused without a saved chat id); a later turn's body cannot move it. Moving is an explicit update. Unsharing a project moves other members' chats out in the same transaction; deleting a member deletes their projects. Every read re-checks visibility, so a chat whose project the member can no longer see answers as an ordinary chat. A chat's `project_id` is returned only to the chat's owner.
3. **Project files are Library attachment rows** with `project_id` set and no chat. The row stores the document's **source** id. Each reader resolves it to the copy they can open: their own row, or a shared copy whose `published_from` is that id (`document_scope.readable_copies`). So a shared project's file reaches another member only while its document is shared in the Library, and a re-share (a new copy id) never breaks the link. Project files are read in every turn of the project's chats, after this turn's attachments and before the chat's earlier ones. They take at most 20 of the 30 attachment slots and always leave 10 for earlier files. Together they read about half of the turn's Library text budget, split evenly, with a 2,000-character floor per file. Their model-facing label is the name the reader's Library shows. A project with files makes every turn of its chats an attachment turn, with the budget and retry path of any chat that holds a file.
4. **Project instructions** are a block in the system text after the member's personal instructions and before the looked-up note. Wrapper tags are defused case-insensitively for every reader, and for a reader who is not the owner the text also goes through the ingest sanitiser's pattern pass (the household trust model: as trusted as a shared Library document from the same member). The block's tokens come off the history share, like personal instructions.
5. **The memory boundary is decided in Postgres on every turn** and handed to the vector search as an id filter on chat summaries (`session_id` / `published_from`), in one place: the `boundary` argument of `services.memory.retrieve_context`. A project chat recalls only summaries of chats in its project (its own, or shared by their owner). A chat outside every project recalls no summary of a chat in a project the member can see, and notes stay out of project chats. A failed lookup recalls no chat summary at all (fail closed). Every chat endpoint that builds context without naming a project gets the outside boundary. MCP memory search stays project-blind, like the **All projects** search.
6. **Search:** chat search takes an optional `project_id`; without it, it searches every project. The project page searches its project by default, with one **All projects** button.
7. **The project page is its own route** (`/chat/projects/:projectId`), not a mode of the chat page, with its own mount of the chat list (sidebar on a desktop, the Chats drawer on a phone).
8. **Unchanged:** document lookup, the Library and "What Lumogis knows" stay household-wide in project chats, with project files first.

## Alternatives Considered

- Shared projects as projected copy rows: two rows per project with no vector to justify them.
- Writing the project id into each summary's vector payload: a second source of truth for a privacy boundary, rewritten on every move, unshare and delete.
- Over-fetching summaries and filtering afterwards: not a reliable boundary at three hits.
- A separate project–document link table: duplicates the Library attachment path.
- Storing the id of the copy the owner picked on a project file: no other member can read the owner's personal row, and a re-share changes the shared copy's id. Rejected for the source id plus a per-reader resolution.
- A project mode inside the chat page: every thread-shaped effect of that page would need a gate. Rejected for a separate page.
- Project chats limited to project files only: hides the household library from household topics; possible later as a per-project switch.

## Consequences

- Easier: isolation between members reuses the visibility filter. Moving a chat or unsharing a project takes effect at the next answer, with no vector rewrite or backfill. Project files inherit the Library's sharing rules and the existing "no longer available" behaviour.
- Harder: every saved turn resolves the member's project chat ids (one indexed query, no cache), and the exclusion list for ordinary chats grows with chats in projects (household-sized; indexed `match any`). Legacy chat endpoints now read Postgres once per turn for the boundary, and a failed read drops chat-summary recall for that turn.
- A project with large files trades history for files on every turn: history can shrink to 17.5% of the budget instead of 58% when the files fill their share. Unused room goes back to history.
- The boundary covers chat recall only. An entry's "mentioned in" list, the recent-chats list (also over MCP), the weekly review and entity evidence ids still show a project chat's summary outside the project. An entity learned in a project chat is known everywhere.
- A chat's shared summary stays shared wherever the chat is filed: moving a chat into a personal project does not hide an already shared summary from other members' ordinary chats.
- Sharing a project never shares its chats; sharing stays per chat.
- A rollback to an older Core ignores projects: project chats answer as ordinary chats, and the older sweep removes project file links (never Library documents).
- Any new recall path over chat summaries must choose a boundary explicitly; `None` means project-blind.

## Revisit conditions

- A household has so many chats in projects that the per-turn id lists measurably slow recall (p95 over 50 ms for the filter).
- Transcript sharing (whole-chat) ships: check that a shared transcript of a project chat is bounded the same way as a shared summary.
- Notes gain a project: extend the boundary to note ids (older note points carry `note_id`, not `session_id`).
- The owner asks for project chats limited to project files only, or for household co-editing of shared projects.

## Status history

- 2026-12-17: Draft created in exploration
- 2026-12-17: Revised in plan review: the owner-or-visible rule, source-id file links read per reader, the fair read share, the separate project page
- 2026-12-17: Finalised by verification — implementation confirmed the revised decision; in verification the long-chat "Start a new chat with a summary" was made to keep a project chat's carried-over summary in its project
