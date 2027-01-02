# ADR-437: A source saved from the internet is never read at home

**Status:** Finalised
**Created:** 2026-12-26
**Last updated:** 2026-12-26
**Decided by:** the owner approved closing the gap (26 December 2026); design by planning (claude-opus-5-6), with two critiques by claude-sonnet-5-6
**Finalised by:** verification 2026-12-26 (claude-opus-5-6)
**Tracker:** LUM-1204
**Amends:** [ADR 388](388-lum-914-core-api-hardening.md) (point 1 on names with both kinds of address, and the consequence that accepted this gap)
**Related:** [ADR 216](216-lum-838-rss-page-outbound-policy.md) (outbound policy), [ADR 436](436-lum-37-add-a-calendar.md) (calendar links)

## Context

ADR 388 keeps a site on the internet from redirecting or linking Lumogis into the home network. It accepted a leftover: whoever controls the name of a saved feed could later point the name itself at a home address. Tests showed that this worked for feeds, watched pages and calendar links. Links in notes were already refused.

A member may save a home address on purpose, and that has to keep working. So the address alone doesn't say whether a home answer is wanted. Where the source was when it was saved does.

## Decision

1. **Each source notes whether it was at home** (`sources.at_home`). The note comes from the read that saves the source, never from the request and never from a separate lookup.
2. **A source saved from the internet is read at public addresses only,** at every step of every check. With no public address left there is no request, and the source shows that its site now points into the home network. The way back is to remove it and add it again, or to give a calendar its link again.
3. **The address that answered decides.** A name can have a home and a public address. For a source at home, and one without a note, home addresses are tried first, and redirects within the home are followed only when a home address answered.
4. **Sources from before keep working** and get their note at the next successful check.
5. **The note is read fresh before each check.** If it can't be read, nothing is requested.
6. **When a calendar gets another link, the new link and its note are saved together or not at all,** in one database transaction.

## Alternatives considered

- **Asking the member whether a source is at home:** one more question that most people can't answer, for something the read already shows.
- **A list of allowed home hosts:** sources at home would stop at the upgrade until somebody filled it in.
- **Remembering the exact address:** home and public addresses change in normal use.
- **Working it out from the name:** home names look like any other name, and a name says nothing about where it points.

## Consequences

- "Home" means every address that is not public, Tailscale's `100.64.0.0/10` included. The home's own public address and public IPv6 addresses of devices still count as internet, as in ADR 388.
- A source that moves from the internet to a home address on purpose has to be added again.
- A home device that is switched off while its source is saved counts as internet when its name gives no address, or a public one as well. Remove it and add it again while it is on.
- An old source whose name points home before its first successful check is taken for a home source. One that never reads successfully gets no note.
- Behind a proxy, which picks the address itself, a source from the internet whose name also has a home address is refused. Naming the host in `NO_PROXY` solves it. A name that only the proxy can look up is not covered.
- Calendars with a login and the optional browser service are not covered.

## Revisit conditions

- Lumogis is used by people who do not trust each other.
- Calendar logins or the browser service get their own check of the address.

## Status history

- 2026-12-26: Finalised by verification.
- 2026-12-26: Repaired after an outside code review: repeated reads while a source is added, answers with an unreadable body, and one transaction for a changed calendar link.
