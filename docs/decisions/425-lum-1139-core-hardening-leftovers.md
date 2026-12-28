# ADR-425: A chat summary is written only by the chat's owner; feed and page reads have a size and time limit; MCP tokens compare as bytes

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** exploration, planning and plan review (claude-opus-5-5), with a critique by claude-sonnet-5-5
**Finalised by:** verification 2026-12-25 (claude-opus-5-5)
**Linear:** LUM-1139

## Context

Three small defects were left over from the Core API hardening work. All three were found by reading the code.

**Chat summaries.** A legacy route (`POST /session/end`) summarises a chat from messages the client sends. It saved the summary under whatever chat id the request named, and it never checked who owned an existing summary with that id.

The summary job runs four steps in order: summarise, extract entities and record them against the chat, save the summary to the search index and Postgres, then tell the knowledge graph. Saving under another member's chat id therefore did three kinds of damage:

- It replaced that member's stored summary text.
- It left the two stores disagreeing.
- It linked the caller's entities to the other member's chat in the knowledge graph. The graph's edge query matched the chat node by id alone.

The current web app no longer uses this route (ADR 281), but it stays for compatibility.

**Feeds and watched pages.** These were read in full, however large. The timeout bounded each network wait but not the whole read, so a server sending one byte at a time could hold a feed check far beyond its timeout. The fetcher for links in notes already has a bounded, deadline-checked read. Feeds can't simply switch to it: they must still work through an HTTP proxy, from sources on the home network, and for XML.

**MCP tokens.** The legacy shared-secret check compared the presented token as text. A token with a non-ASCII character raised an error, so the caller got a server error instead of a refusal.

## Decision

A chat summary is written only for a chat id that the caller owns: the id is not another member's saved chat, and not another member's (or a shared) summary. The rule is the one the chat-save path already uses, `services/conversations.py::assert_writable_conversation_id`; there is no second copy of it.

- Both summary jobs check this before any work. The legacy one skips the work silently, as it already does for a deleted chat. The automatic one fails the job before calling a model, so its usual retry backoff applies instead of a summary being attempted on every sweep.
- The save (`services/memory.py::store_session`) repeats the check before writing the search index.
- The Postgres upsert updates only a personal row of the same owner (`ON CONFLICT … DO UPDATE … WHERE sessions.user_id = EXCLUDED.user_id AND sessions.scope = 'personal' RETURNING session_id`). That makes the database the final, race-free word for summary rows, and a skipped update removes the caller's own index entry that was just written. A database error on the upsert keeps the index entry, as before.
- The knowledge graph links entities only to the caller's own chat node (`DISCUSSED_IN` matches the session by id **and** owner).

Feed and watched-page reads keep their per-wait timeout and also get a byte limit (10 MiB decoded) and a wall-clock deadline for the whole call (30 s), name lookups included. A lookup still running at the deadline counts as a name that did not resolve. They are built from the note-link fetcher's bounded read, watchdog and bounded resolver, keep proxy and home-network behaviour, and ask only for gzip or deflate encodings. The deadline can be overshot by at most one per-wait timeout: closing the client does not wake a read that is already blocked, which then ends at its next byte or its read timeout.

The MCP shared-secret check compares bytes: the presented token as the bytes the client sent (the web framework decodes headers as latin-1, so encoding back with latin-1 recovers them), the configured secret as UTF-8. A secret with non-ASCII characters then works for a client that sends it as UTF-8, and nothing raises. The bearer value is trimmed of ASCII whitespace only: a general trim also removes bytes 0x85 and 0xA0, which end some UTF-8 characters in a header read as latin-1.

## Alternatives Considered

- **An owner condition on the database upsert alone:** rejected. It runs after entities, the search index and the graph have already been written.
- **Refusing another member's chat id in the route with a 404:** rejected. It tells the caller the id exists, it changes the API contract, and the job would still need the check.
- **Retiring the legacy summary route:** deferred. It is a wider change than the bug, so it is noted at the route.
- **Sending feeds through the note-link fetcher:** rejected. It ignores proxies, refuses home-network sources and accepts only HTML.
- **An HTTP client "total" timeout:** rejected. It is not in the released client library, and it would not bound size.
- **A caller-side thread timeout:** rejected. The read and its memory keep going.
- **A `Content-Length` check:** rejected. Chunked responses get past it.
- **Refusing non-ASCII tokens before comparing:** not chosen. It works, but it adds a branch to an order-sensitive check and differs from the pattern used elsewhere.
- **Encoding the presented token as UTF-8:** rejected. It would turn a configured non-ASCII secret from a server error into a permanent refusal.

## Consequences

**Easier:**
- A member's chat summary, its search entry, its entities and its knowledge-graph node can no longer be changed through another account.
- A broken or hostile feed can no longer hold a scheduler thread or fill memory.
- An odd MCP token is a 401.

**Harder:**
- A feed or page larger than the limit stops updating, and its health shows it as not answering. So does a server that ignores the requested encodings and sends brotli or zstd.
- Summaries can't be saved under an id someone else already uses. This is intended. A chat whose id already carries another member's summary row gets no summary; its job fails and waits for the usual backoff.
- Graph edges of this kind written before the fix stay until the admin graph repair removes them (it does so when the entity also has the edge to its own member's node).

**Future work must know:**
- New writers of chat summaries go through the same save, so they inherit the owner rule. New writers of chat rows call `assert_writable_conversation_id`.
- New bounded fetchers reuse the bounded read, a client-closing watchdog and the bounded resolver instead of the client's timeouts.
- Any new shared-secret compare uses bytes; a value read from a header is encoded with latin-1, a configured secret with UTF-8.
- A `web_conversations` row created by another member between the owner check and the summary upsert is not covered by the database guard. It needs that member to learn the id within that moment.

## Revisit conditions

- The legacy summary route is retired. The early check in its job then goes, while the database guard stays.
- The released HTTP client gains a real whole-request deadline and a body-size limit. The watchdog could then be replaced.
- Feed sources report "did not answer" for real feeds that are only too large. The limit is then too low and should rise.
- Chat ids stop being random, server-checked UUIDs (for example, if a client may choose readable ids). The owner rule then needs a reread.

## Status history

- 2026-12-25: Draft created in exploration
- 2026-12-25: Revised during plan review, round 1 — the automatic summary job also checks the owner before any work; feed name lookups count against the deadline; the MCP compare encodes the presented header as latin-1 (its wire bytes) instead of UTF-8, which would have made a configured non-ASCII secret never match
- 2026-12-25: Finalised by verification — implementation confirmed the decision. The owner rule is the existing `assert_writable_conversation_id`; implementation also narrowed the bearer trim to ASCII whitespace so a UTF-8 secret ending in `à` still matches
