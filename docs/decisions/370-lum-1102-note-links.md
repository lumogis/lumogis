# ADR-370: Notes read the page behind a link, as an online lookup, with the page text kept apart from the note's own words (LUM-1102)

**Status:** Finalised (revised: implementation details and verification fixes recorded in "As built")
**Created:** 2026-12-21
**Last updated:** 2026-12-21
**Decided by:** exploration (claude-opus-5-5); revised in plan review (rounds 1 and 2)
**Finalised by:** verification 2026-12-21 (claude-opus-5-5)
**Builds on:** [ADR 216](216-lum-838-rss-page-outbound-policy.md) (per-hop outbound check), [ADR 325](325-lum-977-notes-in-chat-on-save.md) (notes in chat on save), [ADR 329](329-lum-977-learn-from-this-note.md) (Learn), [ADR 343](343-lum-1038-weekly-online-line.md) (an admin does not browse records that reveal a member's personal activity), [ADR 358](358-lum-1092-privacy-levels.md) (privacy levels), [ADR 359](359-lum-56-web-search.md) (web text is untrusted and runs without tools)
**Amends:** [ADR 327](327-lum-977-checklists-pinning-notes-search.md) (the notes search also matches the words of a note's saved pages, not only the member's own fields), [ADR 333](333-lum-977-search-page-finds-notes.md) decision 6 (the Search help text names saved pages)
**Linear:** LUM-1102

## Context

A link saved in a note is stored as a bare address, so chat and the notes search know the link but not what the page said. Reading the page is harder than it looks. The link is typed by any household member, so the fetch is a request that a member controls, made from inside Core's network. The page is text anyone on the internet can write, and the household decided that such text never sits beside its tools. And reading a web page is an online lookup, which the default privacy level, Local only, does not allow. Core already has a per-hop outbound check for feeds and page sources, a durable per-member job queue, trafilatura (which also gives the page title and publish date), and one privacy check for every outbound use. The shared outbound check allows private addresses by default, deliberately, so that feeds can watch LAN pages. It reads the whole reply with no size limit, and the connection resolves the host again after the check.

## Decision

After a note is saved, a background job reads the first three distinct links in the note: the shared link first, then the links in the text by the editor's own rule. The job runs about 20 seconds after the last save and reads the note as it is then, so a link that autosave caught half-typed is never fetched. The save never waits for it and never fails because of it. Reading a link is an **online lookup**: it happens only while the member's effective privacy level allows online lookups, and at Local only the note shows a quiet mark that points to the Privacy page. Member links reach **public internet addresses only**, on the standard web ports (80 and 443): every redirect hop must resolve to global addresses, multicast and deprecated special ranges included in the refusal, and the connection goes to the address that was checked. A host that cannot be looked up in time is never fetched and counts as a site that did not answer, not as a refusal. The whole read, lookups included, has one time limit. A link that looks private or one-time (a sign-in, confirm, reset or unsubscribe address, or one carrying a token or signature) is never opened automatically, because opening it can use it up or act on it; the member can still ask for that one link to be read, and asking for one link never opens another. The job reads one link at a time and hands the next to a later run, because the background queue runs one job at a time for the whole household. An install-wide setting turns link reads off. The reply is capped and must be a web page. Login walls, bot challenges, cookie walls, error pages and pages that need JavaScript are recorded as a reason, not as text. A readable page's text, title, site and publish date are stored in their own table beside the note. Each read page gets its own recall entry, which chat treats as web text (untrusted, and the turn runs without tools), and the notes search matches its words. Editing the link replaces the page, and deleting the note or switching it out of chat removes it. Learn reads only the member's own words. Page text stays with the note's owner and is not copied to the household when a note is shared.

## Alternatives Considered

- **Fold a page excerpt into the note's own recall text:** the smallest change, but text anyone can write would be recalled as the member's own memory, beside the household's tools.
- **File the page as a Library document:** chat would find a document instead of the note, and the Library would fill with pages nobody filed.
- **Render every page in a headless browser:** today's browser overlay skips the outbound check for the address, its redirects and everything the page loads, and it is a large extra service.
- **A hosted reader service:** a third party would see every link a member saves, and it needs an account.
- **Run a separate bookmarking app and import from it:** two more services, for a household that does not use one.
- **Keep the shared private-address default for member links:** any member could save a link to a service inside Core's own network and read the reply back as "page text".
- **Use the page text in Learn:** the people and organisations in an article are not what the member wrote.
- **Read existing links automatically when the privacy level rises:** a level change would start a burst of reads that nobody asked for at that moment. Each mark offers "Read the page" instead.

## Consequences

**Easier:** a member finds a note by the words of the article it links, in chat and in the notes search. The reader (capped, checked at every hop, connecting to the address it checked) and the page check can be reused by later features: reading the page behind a web search result, and checking feed and page sources before they are indexed.

**Harder:** member links and admin-style feeds now follow different destination rules, a deliberate exception to the feed check's "one shared default". A link to a LAN or intranet page in a note is not read. A question whose recall finds a saved page cannot use a tool in that turn. The page check is a set of heuristics. Its thresholds are pinned by test pages written for the purpose and checked against real public pages fetched at check time (copies of other sites' pages are not kept in the repository). A rule change applies to the next read, because no page is kept to check again. When the process-wide egress ceiling is on, link reads fail as unreachable, as feeds and web search already do. `TELEMETRY.md` and the Privacy page gain a line about link reads. The check for private or one-time links is a guess from the address: a one-time link without a telltale word or key is still opened, and the saved address itself reaches the page's site. A saved page is text anyone can write that comes back in every later question it matches, not only in a turn the member chose to search; the turn runs without tools and names the saved pages it used, but a misleading page can still mislead the answer. An install that reaches the internet only through a proxy reads no links.

**Future work must know:**
- Page text always enters chat as web text, with origin `web:<host>` and the router label `web`, never as `memory`.
- A recall entry for a page must not be keyed in a way that the note's own clean-up deletes it.
- Page text never reaches a log line, a job payload, an audit row or an error message. The audit row records the outcome only.
- Any new table of note data must be added to the member export and the user remap lists.

## Revisit conditions

- Households ask for links to LAN or intranet pages in notes to be read: decide an allowlist rule for member links.
- The taint rule for outbound arguments (LUM-1094's web text with tools) ships: reconsider tools in turns that recall a saved page.
- The browser fetch is fixed to check every request it makes (LUM-914): read pages that need JavaScript through it.
- Recall often misses facts deep inside long saved articles: split a page into several recall entries, or file long pages as documents.
- Members ask for Learn to include saved pages: add it as a separate choice, never as part of a note's own Learn.
- "What went online" gains per-member records of traffic other than chat (ADR 343): count link reads there. Until then the page says that link reads are not counted.
- Saved pages make the notes search match words the member cannot see in the note: if members ask why a note matched, mark a match that came from a saved page.

## As built

- **Storage:** migration 106 adds `capture_links` (one row per link, at most three per note, deleted with the note). A read page keeps its text (at most 100 000 characters), title, site and publish date; a page that was not read keeps a reason code and no text. A trigram index serves the notes search over page words, used only for search terms of three or more characters.
- **Fetch:** `services/outbound_signal_fetch.fetch_page` beside the feed fetch, with `require_global` added to the shared address check in `services/outbound_http_url.py`. The default behaviour of the shared check is unchanged for feeds and page sources. The bounded name lookup now lives once in `outbound_http_url.bounded_resolver`. Each read is limited to 5 MiB after decompression, 10 seconds end to end, and at most three checked addresses per hop. Every hop opens its own connection, so a redirect to another name on the same address gets its own certificate check. A watchdog closes the connection at the deadline, so a server that sends its headers one byte at a time cannot hold the read open. The `httpx` and `httpcore` loggers are set to warning level, so no request address reaches the log.
- **Page check:** `services/page_quality.assess`, with six reasons: bot challenge, login wall, cookie wall, error page, needs JavaScript, too little text. Words in scripts written without spaces count one unit per two characters. Checked on synthetic test pages and on ten public pages fetched at verification time: two Wikipedia articles, a documentation page, an RFC, a blog post, a JavaScript-only shell, a sign-in page, an error page, a PDF and a private address. All ten got their expected verdicts.
- **Job:** batch kind `note_links`. Each run reads one link and re-queues itself behind every job already waiting. The page's recall entry is written by the note's own recall sync, which honours the embedder pause. The rows for a note's first links are written by the save itself, so a note saved at Local only shows its mark without waiting for a job. A failed job stores and logs a code only.
- **Private or one-time links:** recognised by credential-like query keys, action-like path segments and an `#access_token=` fragment. Short forms led by an action word count too (`unsubscribe.php`, `verify-email`, `reset_password`). Pressing "Read the page" on such a link counts as consent for ten minutes, for that one link only. Re-numbering the links during an edit never renews an old press. The same check is asked about every redirect target before it is looked up or requested, so a shortened link that leads to such an address stops there as `private_link`, unless the member pressed "Read the page".
- **Chat:** `memory.retrieve_context` always leaves saved pages out, so MCP and the OpenAI-compatible route never receive page text. Only `/api/v1/chat` searches saved pages (`memory.retrieve_note_pages`, at most two per turn). Each page found is scanned like a web search result and joins the web bundle after the context-building hook. A turn holding one runs without tools and shows the step "Used pages saved in your notes".
- **Recall threshold:** `NOTE_PAGE_RECALL_THRESHOLD = 0.54`, measured on `nomic-embed-text`. The lowest on-topic score was 0.588, the highest of 36 off-topic and everyday pairs 0.494, and the midpoint was rounded down. On questions not used to set it, on-topic scores were 0.570–0.724 and everyday questions 0.356–0.543. The one over the line was "what did the plumber quote" against a heat-pump page: close in topic, and its cost is a turn without tools. Measure again when the embedder changes.
- **Audit and privacy:** each read writes one `note_link.read` audit row with the outcome only. An admin reading another member's Activity does not see these rows. `TELEMETRY.md`, the privacy level wording and the Search help name link reads. "What went online" says that link reads are not counted there. `LUMOGIS_NOTE_LINK_READS=false` turns link reads off for the whole install.
- **Not done:** notes saved before this release are read on their next edit; there is no read at upgrade.
- **Known limits, accepted:**
  - Each page read also rewrites the note's own recall entry and its household copies, because the handler runs the note's whole recall sync. This is extra embedding work, not a wrong result.
  - The private-link check is a guess from the address. It matches action words as whole path segments or as short forms led by one (`/unsubscribe.php`, `/verify-email/…`, `/reset_password/…`); a one-time link without such a word or key is still opened.
  - The browser end-to-end test proves only the Local-only mark. A readable page needs internet access, which the test stack does not have.

## Status history
- 2026-12-21: Draft created by exploration
- 2026-12-21: Revised during plan review, round 1. Added: standard web ports only, multicast refused explicitly (the address library calls multicast global), links that look private or one-time are not opened automatically (opening them can use them up), one link per job run because the queue is a single worker, and an install-wide off setting. The main decision is unchanged.
- 2026-12-21: Revised during plan review, round 2. A failed or slow name lookup is "the site didn't answer", never a refusal, and is never fetched. "Read the page" acts on one link. A member's link reads are hidden from an admin reading that member's Activity, as their chat routes are (ADR 343). Amends ADR 327 and ADR 333 decision 6. The page check is tested on real pages fetched at check time instead of committed copies, and keeps no version number. The main decision is unchanged.
- 2026-12-21: Finalised by verification. The implementation confirmed the decision. The recall threshold was measured on the real embedder, and two read-deadline and connection fixes and a consent fix are recorded in "As built".
- 2026-12-27: The check for private or one-time links now also covers redirect targets; before, only the link as written was checked. The main decision is unchanged.
