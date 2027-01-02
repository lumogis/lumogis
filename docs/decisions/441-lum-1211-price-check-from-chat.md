# ADR-441: A price check can be started from a chat

**Status:** Finalised
**Created:** 2026-12-26
**Last updated:** 2026-12-26
**Finalised by:** verification 2026-12-26 (claude-opus-5-6)
**Decided by:** the owner said yes to starting a price check from chat, also from the phone (26 December 2026); design by planning (claude-opus-5-6), with a critique by claude-sonnet-5-6
**Tracker:** LUM-1211
**Related:** [ADR 440](440-lum-1210-browser-marketplace-search.md) (the search in the member's browser; decisions 1, 5 and 6 are amended here), [ADR 431](431-lum-1198-shared-lists-from-home-assistant.md) (a command read by code)

## Context

A search could only be started in the extension's panel, so only at the computer. A member wants to ask in a chat, also on the phone, and find the prices in the answer.

## Decision

1. **The browser asks; Core never connects to it.** With **Start searches from chat** switched on in the panel (off by default), the extension asks Core every 30 seconds for a search. It runs it with the same run as the panel, in its own window that does not take the focus, and sends the offers back.
2. **What Core hands over is a choice from a fixed list:** search words (80 characters), one of three site names (Facebook Marketplace, eBay, Gumtree) and a highest price. No address, no click, no script. The extension checks each again and builds the address from its own rules. The limits of ADR 440 stay in the extension.
3. **Only sites the member has seen the warning for.** The browser names the sites it may search (Chrome's permission and the warning accepted in the panel). Core hands over no other.
4. **Only the member's own typed message starts a search.** Code recognises the whole message, in English or German, with the site named. No model decides it, so text from a mail, a document or a web page can't start one, and a suggested follow-up question that would is dropped.
5. **One unfinished search per member.** It ends when the result arrives, when the member stops it or edits its question away, after 10 minutes if no browser took it, or after 3 minutes without a sign of life. It is never tried again by itself.
6. **The answer is written by code:** the usual price (the middle half, from 5 offers on) and the five cheapest offers. Titles are scanned for hidden instructions and made plain; links are built again and can only be offer pages of the searched site.
7. **A price check from chat is an online lookup and follows the privacy level.** At Local only Core starts none and says why, and it hands a waiting search to no browser while the level does not allow lookups. **Answer at home** never starts one.

This amends ADR 440: Core can now send the browser a wish to search (decision 1); the wish is stored until a day after the search ended and the found offers stay in the chat (decision 5); starting from the phone is now part of it (decision 6). Forms, writing to sellers and scheduled searches still each need a decision of the owner's.

## Alternatives considered

- **Core connecting to the browser:** gives Core a way into it.
- **A model deciding that a message is a price check:** a planted text could start a search. A fixed sentence can't be planted.
- **The general job queue:** its jobs are run by Core's own workers and tried again. Here another device takes the job and there is never a retry.
- **A usual price from sold listings:** needs other pages of each site. Not now.

## Consequences

- A fault or an intruder in Core can now start a search for words of its choice on a site the member has already allowed. It still can't open an address, click, type anywhere else or write to anyone.
- A stolen browser key can now also take the member's waiting search (words, site, price) and write a well-formed list of offers, with links to those sites, into that one answer. It still reads no chat, note or document.
- The extension asks every 30 seconds while the switch is on, so over plain `http` the key is offered more often to whatever has the home's address in another network, as ADR 440 says. The guide recommends the secure address.
- The computer has to be awake with the browser open, otherwise the answer says so.
- Offer titles become part of the chat, so later turns hand them to a model like all chat text.
- When a browser last asked, and for which sites, is held in memory only; after a restart of Core it is known again within a minute.
- A chat copied while a search runs keeps the waiting text; the original gets the answer.

## Revisit conditions

- Members want to be told when the answer is there.
- More sites, several sites in one message, or a distance from chat are wanted.
- Pages turn out not to load in a window behind others or on a locked computer.

## Testing retrospective

The whole way ran with real parts: a phone-sized chat page, Core with Postgres, the built extension in Chromium and Gemma 4 12B, against an invented marketplace with twelve drone offers. The request had no highest price.

- **All twelve were judged as intended:** eight fit; propellers, a wreck, a wanted ad and a sold drone were left out. A drone listed at $1 with $350 in its text was counted at $350 and said so. One sold far below the others carried the warning.
- It took seven minutes on a computer without a graphics card.
- Two reviews of the code found nine smaller faults, all repaired. Most were ways to write the sentence that were not read ("find me a …", "price check … marketplace"), or ordinary questions that were taken for a price check.
- Untried: the real sites, Edge, a covered window and a locked screen.

## Status history

- 2026-12-26: Proposed, written with the code
- 2026-12-26: Finalised; verification (claude-opus-5-6) confirmed the decision against the code and the run with the real model
