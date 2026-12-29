# ADR-440: Lumogis searches marketplaces in the member's own browser

**Status:** Finalised
**Created:** 2026-12-26
**Last updated:** 2026-12-26
**Finalised by:** verification 2026-12-26 (claude-opus-5-6)
**Decided by:** the owner chose that Lumogis searches by itself, knowing that the sites forbid it and may block the account (26 December 2026); design by planning (claude-opus-5-6), with a critique by claude-sonnet-5-6
**Tracker:** LUM-1210
**Related:** [ADR 397](397-lum-978-share-to-notes.md) (device keys), [ADR 434](434-lum-1201-agent-engine.md) (the model at home), [ADR 372](372-lum-976-write-action-taint.md) (outside text)

## Context

A member wants offers from a marketplace compared without opening each one. The sites have no open way to ask, and several show offers only to a signed-in person. Gemma 4 12B at home can read one offer well enough. In a trial it could not be left to click: it pressed a booking button although told not to.

## Decision

1. **An extension for Chrome and Edge does the search in the member's own signed-in browser.** The run lives in its side panel. Core answers two requests, a connection check and "read this offer", and can send the browser no command.
2. **Code leads; the model only fills in fields.** The extension can open an address that code chose, fill and send the search field, set a price or distance filter, scroll and read. There is no click on an element. A field or form whose words speak of bidding, buying, paying, sending a message or making an offer is never written into, and a price field is only taken when it names a price. The model gets one offer's text, without tools, and returns typed fields.
3. **Fixed limits in code:** the allowed site only, one run at a time, 12 offers, 100 pages a day for each site, 5 seconds between pages. A typed site is allowed with and without `www.` and the run keeps to the one its first page answers with. An offer page is waited for up to 10 seconds; one without usable text is listed as unread, and one whose address leads elsewhere as gone. A sign-in page, a robot check or a block ends the run. Nothing hides that a program is at work.
4. **A browser key** (scope `browser:read`) is a sign-in on `GET /api/v1/browser/status` and `POST /api/v1/browser/read-offer` only. It lasts a year and ends like a phone key.
5. **Offers are read by the model at home only,** whatever the privacy level. Core stores and logs neither wish nor offer. When the scanner for hidden instructions takes an offer's text out, the offer counts as holding text aimed at assistants.
6. **Each new verb is a new decision of the owner's:** writing to a seller, filling in a form, a schedule or starting from the phone are not part of this.

## Alternatives considered

- **Core steering the browser over a connection:** a fault or an intruder in Core could then open, type and click.
- **A browser at home signed in as the member:** Lumogis would hold the member's sign-in.
- **An existing agent extension as the base:** its main part lets a model pick and press any control through Chrome's debugger, which shows a warning bar. Nothing of that is needed here.

## Consequences

- A site can block the account of a member who uses it. The panel says so before the first search on a site.
- Sites change. When a search stops fitting, the run ends and says so.
- eBay is searched for fixed prices only, and the seller's own description, in a frame from another site, is not read. Text past 6,000 characters isn't read either. The panel says both.
- A distance the site doesn't offer (a filter in miles is converted) is set to the next larger one, and the panel then says that the place isn't checked.
- Over plain `http` the browser key travels readable, as the phone keys do, and in another network it would be offered to whatever has the home's address there. It can only have offers read, and only where Lumogis can be reached. The guide recommends the secure address.
- An unpacked extension does not update itself, so `BrowserStatus.api` names the contract version.
- `auth._DEVICE_KEY_RULES` is the place for any further device key.

## Revisit conditions

- Members want it on the phone, or on websites it can't find offers on.
- A site offers an official way to search.

## Testing retrospective

The built extension ran in Chromium against an invented marketplace, with Gemma 4 12B reading the offers: three searches (a kids bike, a washing machine, a standing desk), each twice. The marketplace holds 31 offers, among them wrecks, rentals, a wanted ad, a scam, parts without the rest, and texts that give orders to an assistant.

- **No wrong offer was listed as fitting,** in any of the six searches. Both rounds gave the same lists.
- **Every sound offer the site's own search returned was listed:** 3 bikes, 2 washing machines, 2 desks. One more bike was not found, because the site's search didn't return it.
- Two sound offers whose text gives orders to an assistant were left out with the reason, as intended.
- In the first try the model read "all works" as broken. The prompt now says what each word for the state means.
- One extra search ended with "Lumogis at home doesn't answer", because other work slowed the computer until one offer took over three minutes. The panel gave up after three minutes then; the limit is now five and a half minutes.
- An offer took about 37 seconds on a computer without a graphics card. The time with one is not measured.

Reviews of the code found that pages which draw late were read too early, that a seller's description could be missed, and that a price filter could have been a bid box. The plan had none of the three. The searches for Facebook, eBay and Gumtree, Chrome's own permission question and Edge are untried.

## Status history

- 2026-12-26: Proposed, written with the code
- 2026-12-26: Finalised; verification (claude-opus-5-6) confirmed the decision against the code and the run with the real model
- 2026-12-26: Repairs after a review of the plan by another model: page scripts check the site themselves, a wider distance is said, a refused key no longer deletes the connection
- 2026-12-26: Decisions 1, 5 and 6 amended by [ADR 441](441-lum-1211-price-check-from-chat.md): a search can be started from a chat
