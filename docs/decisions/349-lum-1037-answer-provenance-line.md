# ADR-349: One line under each answer — where it ran, whose things it used, and links to known names

**Status:** Finalised
**Created:** 2026-12-15
**Last updated:** 2026-12-15
**Decided by:** exploration (claude-opus-5-5); revised in plan review (round 1)
**Finalised by:** verification 2026-12-15 (claude-opus-5-5)

**Builds on:** [ADR 338](338-lum-878-chat-router-slice-1.md) (the route saved on each answer), [ADR 287](287-lum-1015-chat-basics.md) (cited sources that open), [ADR 281](281-lum-994-chats-saved-on-server.md) (chats saved by Core).

**Linear:** LUM-1037

## Context

Lumogis already knows, for every chat answer, where it was made (the route saved on each answer, [ADR 338](338-lum-878-chat-router-slice-1.md)) and which household documents it read, each with its scope and owner (internal fields of a citation). Members saw only a small house or cloud icon above the answer and a "Looked at" row that did not say whose each document is, and names in answers were plain text even when "What Lumogis knows" has a page for them. Two constraints shape the design: another member's personal items must never be counted or linked, also when a household chat is read by someone other than the asker; and links must come from ids Core resolved, not from guessing in the browser.

## Decision

Each finished answer shows one plain-words line, built from the saved route: "At home" or "{model}, online", then, when it used the reader's things, how many were the household's and how many the reader's own ("At home · used 2 household items and 1 of yours"). The line replaces the header icon and opens the sources, grouped "Yours" and "Household". A failed answer keeps the where part (and the warning mark when something Auto keeps on this computer went online), with no counts. Core labels each source `yours` or `household` for the reader, on the stream and again on every chat read, from the visibility lookup it already does; the label is never stored and no owner id reaches the browser. A source the reader cannot open is not counted.

When an answer finishes, Core matches the answer text against the names and other names of entries the asker can see and has not hidden, sends the matches on the stream and saves them as hints with the answer (`web_messages.entity_refs`, migration 102); on every read it keeps only the entries that reader can see. The browser only places the links Core sent: it finds each sent name in the answer's plain text, longest name first and never inside a span another link already took, and links it to the entry page; it never links a name Core did not send. One shared set of test cases holds Core's matching and the browser's placement to the same result.

## Alternatives Considered

- Sending each source's owner to the browser to work out "yours" there: it exposes other members' identifiers.
- Saving "yours" or "household" with the answer: wrong for any other reader of a household chat and stale after unsharing.
- Linking only entries whose graph facts went into the answer: links nothing with the knowledge graph off, the default.
- Looking names up from the browser through entry search: search returns no ids, matches substrings only and would guess.
- Asking the model to mark names: the default local model would invent or miss them.
- A matching library or NLP toolkit: not needed at household scale; a plain lookup is enough.
- A per-member cache of the entries to match: entries change through extraction, merge, edit, share, unshare and hide, and a stale cache would link a hidden or unshared entry until it expired.

## Consequences

- Easier: one place under the answer says where it ran and whose things it used; the household icon in Settings, the weekly line ([ADR 343](343-lum-1038-weekly-online-line.md)) and the audit row keep reading the same route.
- Easier: labels and links are checked per reader on every read, so if household chats are ever read in full by other members, nothing of another member's personal things is counted or linked for them. Today another member opening a household chat sees its summary only, not its messages. One gap remains for that future reader: a link to the asker's own published entry is saved under the asker's personal entry, which the other member cannot open, so it is dropped for them until the read maps it to the shared copy.
- Harder: every new kind of source shown under an answer must set its `yours` / `household` label at the same two places (stream and read), or it is not counted.
- Harder: the name match can link a junk or ambiguous entry; the rules limit this: only entries past the existing quality gate (not staged), minimum length, single-word names only for people, organisations and projects and only when capitalised, ambiguous names linked only to the reader's own entry, at most twelve links per answer, and Hide.
- The match runs once, after the last model token and before the stream's final chunk. It is bounded by a two-second statement timeout on its one query; any failure means no links, never a lost answer. A member who leaves while it runs gets the answer saved complete, without links.
- Answers saved before this change get labels at once but no name links.
- While an answer streams, the line is not shown (the More actions menu still names where it runs).
- A future "cleaned" route path (the content check) adds one wording to the line.

## Implementation notes

- Core runs the browser's placement rule on the masked answer and drops any name the browser would place somewhere other than where Core found it (a shorter name that only repeats inside a longer one). No link is better than a wrong one. The shared test cases pin both sides.
- Two tokens of one name may be separated by one to three of space, tab, `.`, `-`, `'`, `’` and `&` (so "AT&T" and "Smith & Sons" link). Any other character between them, including Markdown syntax, ends the name, because the browser could never find it inside one text node.
- The answer's save names the `entity_refs` column only when there are hints, so its retry without the display columns, and every answer without links, saves even on a database that lacks the column.

## Revisit conditions

- Notes, earlier chats or graph facts become listed sources under an answer: they join the counts.
- A household passes about 50,000 visible entries, or the match shows in chat latency: switch to a compiled matcher.
- The content check ships its `cleaned` path: add its wording to the line.
- Members report wrong links often enough that the rules need an "entries to never link" list.
- Whole household chats become readable by other members: map a link to the asker's own published entry to the shared copy that reader can see.

## Status history
- 2026-12-15: Draft created in exploration
- 2026-12-15: Revised during plan review, round 1 — the browser does search the answer for the names Core sent, so the decision now states the placement rule (longest first, no overlapping links) instead of "never matches names itself"; the claim about other members reading a household chat was corrected (they see no messages today) and the published-entry gap recorded; the junk-link rules were tightened (single-word names only for people, organisations and projects; at most twelve links).
- 2026-12-15: Finalised by verification — implementation confirmed the decision. Added from implementation: Core drops a name the browser would misplace, `&` may join two tokens of one name, and the save names the new column only when there are hints. Failed answers keep the where part of the line.
