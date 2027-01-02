# ADR-388: The internet can't lead a feed into the home network, and hard limits hold in every mode

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** the owner (point 1); planning and an independent plan review (the rest)
**Finalised by:** verification 2026-12-23 (claude-opus-5-6)
**Tracker:** LUM-914
**Amends:** [ADR 216](216-lum-838-rss-page-outbound-policy.md) (redirects and links to private addresses), [ADR 169](169-lum-41-capability-invoke-contract-v1.md) (`is_write` default), [ADR 258](258-lum-962-approvals-do-mode-flip.md) (hard limits under Do)
**Amended by:** [ADR 437](437-lum-1204-sources-stay-where-they-were-saved.md) (LUM-1204, 2026-12-26). A source saved from the internet is read at public addresses only. This replaces the consequence below that accepted a saved name moving to a home address, and in point 1 the rule for names with both kinds of address: the address that answers decides.

## Context

The second security audit left three Low or informational findings in the Core API: where feeds, watched pages and the mailbox test may connect; a capture upload that was read whole before its size was checked; and gaps in the Ask/Do rules.

ADR 216 kept home network addresses open for feeds and pages because only an admin could add one. Since ADR 217 every member can. A member can therefore point a watched page at Lumogis's own internal services, or at any device in the house. So could a site on the internet, with a redirect or a feed link.

## Decision

1. **A household is a circle of trust; the internet is not.** Every member may add feeds and pages at home network addresses, with no difference between members and admins. Once a site on the internet has answered, no redirect or feed link of its may lead to a home network address. Tailscale's `100.64.0.0/10` counts as home here. A typed name with both a home and a public address counts as home, because some home routers give a device both.
2. **Feeds and pages connect to the address that was checked.** The name is not looked up a second time, so it cannot answer differently. A name that did not resolve during the check is not fetched. When the environment names a proxy, the proxy looks the name up and this does not apply.
3. **A feed's body is only ever read as text.** The feed parser fetches or opens a string that is an address or a path, so it gets a stream. This was an older gap that would have undone points 1 and 2.
4. **The mailbox test answers with fixed codes.** Only a refused login is told apart from "could not connect".
5. **A capture upload is read up to its limit and no further.**
6. **A hard-limited write is refused in every mode**, and no route puts a connector with a hard-limited action in Do. Such a connector can always be put back to Ask.
7. **A capability tool that does not declare `is_write` counts as a write**, so it asks first.
8. **An admin may still start another member's approved proposal.** Only the owner can approve it, so this changes when it runs, never whether. An audit log line now names the admin.

## Alternatives considered

- **Private addresses off for everyone when sign-in is on** (the audit's suggestion): Paperless, CalDAV, Home Assistant and mail servers at home would stop at the upgrade until each host was listed. The setting stays available.
- **Home network addresses for admins only**: built first, then dropped. The owner decided that a household, most likely a family, should not need rules between its members, and the messages and settings around it made a simple page complicated. Accepted with it: a member, or someone in a member's account, can have Lumogis open an address at home and read what a feed or page there says.
- **Blocking only Lumogis's own service names**: other devices in the house stay reachable, and the list goes stale.
- **A body limit in Caddy**: one number for the whole site would have to follow three limits an operator can change.
- **Requiring `is_write`**: older capability services would stop registering instead of asking.

## Consequences

- Sources at home addresses keep working. A source on the internet that redirects or links into the home network stops, and records a failed check.
- Whoever controls the name of a feed that a member follows can still point that name itself at a home address, or give it both kinds of address and then redirect to one at home. The answer reaches only the member.
- A capability whose read tools omit `is_write` needs approval until its manifest says `false`. The knowledge graph service already says so.
- On a home network with public IPv6 addresses, devices are not recognisable as private; nor is the home's own public address.
- Mail connections still look the name up again after the check. The window is short and was already documented.
- The multipart parser writes an upload to a temporary file before the route runs. The limit protects memory, not temporary disk.

## Revisit conditions

- Lumogis is used by people who do not trust each other, such as a shared house or a club.
- A shipped action becomes hard-limited.

## Status history

- 2026-12-23: Finalised by verification.
- 2026-12-26: Amended by ADR 437 (saved names that move into the home network).
