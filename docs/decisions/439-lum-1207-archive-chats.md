# ADR-439: A chat can be archived: off the list, still known

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** the owner approved archive for tidying up and delete for forgetting (25 December 2026); design by planning (claude-opus-5-6), with a critique by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1207
**Related:** [ADR 298](298-lum-1014-chat-tools.md) (pins), [ADR 281](281-lum-994-chats-saved-on-server.md) (saved chats)

## Context

The only way to get a chat off the list was to delete it, and deleting means that Lumogis forgets it.

## Decision

- **Archive is only about the list.** A date on the chat, `archived_at`. Messages, summary, search entries and what Lumogis learned stay, so answers are the same before and after.
- **Archived chats are in no chat list** (the list, the pins, the project's list, the recent chats on the Search page). Chat search finds them and says so. **Archived**, at the top of the chat list, shows them and brings them back. It appears only when something is in it.
- **Writing in an archived chat brings it back.**
- **A chat is never pinned and archived.** Archiving clears the pin, pinning brings back.
- The project and the copy shared with the household stay as they are.

## Alternatives considered

- **Leaving archived chats out of recall too:** that is what deleting is for; a member could no longer tell why an answer got worse.
- **Archiving by itself after some time:** nobody asked, and a chat that vanishes looks lost.
- **Ordering the archive by archive date:** needs a second paging cursor for little gain.

## Consequences

- A new list of chats must decide about archived ones; a new way of writing into a chat must clear the date.
- Chats that exist only as a summary, from before chats were saved, can't be archived.
- After going back to an older version, archived chats are in the list again.
  That version can pin such a chat or write into it without clearing the date. After the next update it is under Archived again, and **Bring back** returns it.

## Revisit conditions

- Members ask to archive many chats at once.

## Testing retrospective

The rules ran against a real Postgres, and the whole path once in a browser against a running Core, on a phone-sized and a desktop screen. The reviews found that an open chat with no saved messages offered **Archive**, which Core refuses, and that the chat list learned only at the end of an answer that writing had brought a chat back. Both are tests now.

## Status history

- 2026-12-25: Finalised by verification, implementation confirmed the decision
