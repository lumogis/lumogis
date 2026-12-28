# ADR-366: A free secure address at home on the Docker install: Lumogis Home DNS, with the certificate issued by Caddy (LUM-331)

**Status:** Finalised (revised: implementation deviations recorded in "As built")
**Created:** 2026-11-16
**Last updated:** 2026-12-21
**Decided by:** exploration (claude-opus-5-5), after Thomas decided on 2026-11-16 that remote access stays paid; revised in plan review (rounds 1 and 2)
**Finalised by:** verification 2026-12-21 (claude-opus-5-5)
**Amends:** [ADR 115](115-lum-521-operated-household-cert-dns01.md) (the name service: the Public Suffix List is no longer a prerequisite; new endpoints; abuse control moves into the service)
**Amended by:** [ADR 275](275-lum-996-secure-address-release.md) (release registration value, "the name is new", in-place re-apply), [ADR 276](276-lum-1004-ca-switch-restarts-caddy.md) (a CA switch restarts Caddy), [ADR 340](340-lum-1020-secure-address-rejected-key.md) (a rejected key re-registers once; the owed delete runs under the progress lock)
**Builds on:** ADR 145 (name-service hardening)
**Linear:** LUM-331

This record was written on 2026-11-16 and finalised once the feature had shipped (0.14.0) and its live proofs had run. ADRs 275, 276 and 340 refined it after it was drafted. Where they differ, they win, and "As built" below points to them.

## Context

Over plain HTTP on the home network, browsers withhold the microphone, Web Push, Android installation and offline use from household phones. ADR 115 designed "Lumogis Home DNS": each household gets a permanent `{name}.homes.lumogis.app` that points at the box's home-network address, and the box obtains a Let's Encrypt certificate through DNS-01 via a Lumogis-run Cloudflare Worker (the name service). The certificate key never leaves the box. ADR 115 was built for a native install that is now paused, so its Worker existed but was not deployed.

On 2026-11-16:

- Thomas decided that remote access stays paid (ADR 101, LUM-506). A secure address at home is free and needs nothing installed on phones.
- A Public Suffix List entry for `homes.lumogis.app` was declined. Let's Encrypt renewals do not count against the per-domain limit, so only first certificates use the shared `lumogis.app` allowance.

The Docker install differs from the native one:

- no supervisor process runs on the host;
- containers cannot see the host's home-network address;
- the client and its registration value are public AGPL code.

## Decision

Bring Home DNS to the Docker install as an **opt-in admin switch**.

- **Certificate:** the `lumogis-caddy` image is built with the `caddy-dns/acmedns` module, and **Caddy obtains and renews the certificate itself** (DNS-01, renewal timed by ARI). The name service gains an acme-dns-compatible `POST /update`, scoped to the household like `PUT /txt`.
- **Core:**
  - holds the Ed25519 device key and registers with the name service;
  - keeps the A record current. It learns the address from a `stack-control` host-network helper on Linux, else from the home-network `Host` the admin used, else it asks the admin;
  - writes Caddy's household site block;
  - reports status by probing the certificate Caddy serves.
- **Router rebind filters** are detected on the server and on each device. Only a device that passes the check is offered the secure address. A router guide covers the common families. Nothing ever redirects: the plain home-network address keeps working.
- **The name service keeps a budget of first certificates** in a Durable Object ledger: a global allowance, a per-address sub-budget (IPv4, or IPv6 /64), a live-household cap and hourly cleanup. Renewals are exempt. Core reads it first with `GET /budget`.
- **The name service accepts only RFC 1918 addresses in `PUT /a`**, so no `*.homes.lumogis.app` name can point at an internet host.
- **Turning off** removes the household site block and deregisters the A and TXT records (`DELETE /register`); the household keeps its name for a later Turn on.
- **The refresh cookie keeps its name** (`lumogis_refresh`). Sibling households share `lumogis.app`, so another household's page can plant cookies: the server reads every copy sent, uses the one that verifies, and logout revokes every copy that verifies. Lumogis Search parses the cookie by name, which ruled out a rename.
- **Cross-site protection on any `*.homes.lumogis.app` host is stateless:** a write must carry `Origin` equal to `https://` + `Host`, even when `LUMOGIS_PUBLIC_ORIGIN` is unset, because without a Public Suffix List entry sibling households are same-site.
- **Household blocks get no HSTS**, so a lapsed certificate cannot lock a household out.
- **The CSP `connect-src` allows `https://*.homes.lumogis.app`** for the on-device reachability check.

## As built

The decision held. These are the ways the shipped code differs from the text above, or adds to it.

- **Refresh cookie: no cap on the copies read.** The plan capped them at 8. A sibling household can plant cookies with a longer `Path`, which browsers send first, so a cap could hide the real one. The request header size bounds the list, and junk fails JWT parsing before any signature check.
- **Caddy start-up guard.** `docker/caddy/preflight.sh` validates the configuration only when a household site exists (`home.caddy`). If the site is rejected, Caddy starts without it and stack-control records the fact, so the home-network address always serves. The 10-minute job re-applies a fixed site, or removes one that is still rejected, with no manual step.
- **Caddy site files:** a `caddy-home` volume, written by Core and read-only for Caddy (`nocopy`); Caddy imports `/etc/caddy/home.d/*.caddy`; routes and headers come from one `(lumogis_routes)` snippet; HSTS stays in the main block only.
- **stack-control** gained `GET /host-lan-address` (a fixed-argument `--network host` helper run by image digest; never run on Docker Desktop), `POST /caddy/apply`, `POST /caddy/reload` (never returns Caddy's stderr; logs are redacted) and `GET /caddy/home-status`. The generic restart allow-list is unchanged. ADR 276 later added `POST /caddy/restart`.
- **One progress lock** serialises the 10-minute job, the 30-second job and a route's background task, and the snippet step re-checks the generation under the state lock before it renames the file. Review found that two runs could register twice, and that a Turn off during the snippet step could leave the household block live.
- **Certificate probe:** a connection closed mid-handshake (a Caddy restart) counts as `unreachable` and keeps the cached certificate, while a TLS alert (no certificate for the name) clears it.
- **`lan_address_unknown`** is a sticky error that a new address clears.
- **Name service:** the budget gate also covers the older `PUT /txt`, which would otherwise bypass the budget with the public registration value. A stale timestamp answers `bad_ts`, which Core reads as clock skew. Challenge writes are throttled per household (10 an hour), live households are capped per address (3 per IPv4 address or IPv6 /64), and a household abandoned for 100 days expires.
- **Later decisions on top of this one:**
  - **ADR 275:** a release install registers with a public release value (`DEFAULT_REGISTRATION_SECRET`) that rotates through a list in the name service; "the name is new" for 35 minutes after a registration, so a cached miss is not reported as a router block; a settings change re-applies the site in place; detection runs when the page opens.
  - **ADR 276:** a CA switch restarts Caddy when the other CA's certificate is still served.
  - **ADR 340:** a 401 anywhere in the turn-on sequence re-registers once, and the owed delete after Turn off runs under the progress lock.
- **Where it lives:** Settings → Home address (it started as Admin → Secure address and moved when the admin pages joined one Settings).

## Live proof

The live proofs ran on 2026-11-18 against the deployed name service, on the development box (Let's Encrypt staging) and once with production on a Mac running Docker Desktop, with an iPhone behind a UniFi router:

- issuance and renewal information;
- an iPhone and a Mac opening the address on home Wi-Fi;
- Docker Desktop address entry;
- an address change reaching the A record within seconds;
- Turn off with the name service unreachable, then the owed delete;
- dictation at the secure address;
- the start-up guard with a broken site, and recovery once it was fixed;
- an old compose file without the volume (`caddy_volume_missing`);
- off and on again within a minute (same name, same certificate);
- a restore from a backup holding an older state file, which re-registered under the same name (on the same box; no second box was used).

A two-file Release install was proved later (LUM-998), and the release smoke turns the address on for every release (ADR 278). Thomas accepted three proofs without running them: a phone on mobile data (covered by the name service's tests), an automatic DHCP change (the manual address change passed) and Android behind a Fritz!Box (no such router in the house). Pass 8 was a one-time acceptance test, not a check repeated for each release.

## Alternatives considered

- **A custom libdns Go provider for the existing name-service API:** same behaviour, but Lumogis would own Go code. It stays the fallback if the acme-dns module ever cannot target the name service.
- **ACME in Core (Python), writing certificate files for stock Caddy:** more Lumogis code, unconfirmed ARI support, the key passes through Core, and Caddy reloads on every renewal.
- **A separate ACME sidecar:** no gain.
- **Host networking for Core or Caddy:** breaks the compose network model.
- **A Tailscale sidecar:** gives away paid remote access.
- **A local CA:** every iPhone needs a trust ritual.
- **A Public Suffix List entry:** refused by the list's policy, and not needed.
- **Renaming the refresh cookie to `__Host-`:** Lumogis Search parses it by name.

## Consequences

**Easier:**

- A household turns on one switch. Phones install nothing, and the address never changes.
- Renewals are robust and exempt from Let's Encrypt's limits.
- A paid relay could later make the same name work away from home (LUM-506).
- The Lumogis-owned code stays small: a few name-service endpoints and a Durable Object ledger, one Core package (`orchestrator/services/home_dns/`), one Settings page.

**Harder:**

- Lumogis runs its first household-facing service: the name service, the zone, CAA, certificate-transparency monitoring and budget alerts.
- `lumogis-caddy` is an `xcaddy` build with a pinned third-party module.
- `stack-control` carries Caddy validate, apply, reload, restart and status endpoints and a host-network helper.
- Some routers need one setting changed.
- Without a Public Suffix List entry, households share `lumogis.app` for rate limits (the budget limits the impact), for cookies (each copy is verified) and for SameSite (`Origin` is enforced on the secure host).

**Future work must know:**

- The name-service contract is shared by every client. Changing it needs an amendment to this ADR or ADR 115.
- Making the secure address the main address (`LUMOGIS_PUBLIC_ORIGIN`, an HTTP→HTTPS redirect) and a short HSTS on household blocks are separate decisions that have not been made.

## Revisit conditions

- The acme-dns module cannot target the name service without CNAME delegation: switch to the custom Go provider.
- Let's Encrypt counts renewals against the per-domain limit again, or refuses the rate-limit override at scale: reconsider a Public Suffix List entry or a second registrable domain.
- Fake-household abuse outgrows the budget: add a stronger registration proof (proof-of-work or per-install attestation).
- Docker Desktop gains host-network visibility of the home network: simplify address learning.
- The relay (LUM-506) ships: the same page offers "works away from home" as the paid upgrade.

## Status history

- 2026-11-16: Draft created by exploration (v2), replacing a conditional Tailscale draft.
- 2026-11-16: Revised in plan review round 1: refresh cookie verifies each copy instead of a rename; no HSTS on household blocks; CSP zone wildcard for the device check; `Origin` enforced on the secure host; Durable Object budget with a per-address sub-budget and `GET /budget`.
- 2026-11-16: Revised in plan review round 2: `PUT /a` RFC 1918 only; the ledger takes idempotent first-certificate consumption, IPv6 /64 keying, a live-household cap, hourly TXT cleanup and never-issued expiry; stateless `Origin` rule on zone hosts (also on logout).
- 2026-11-18: Amended by ADR 275 and ADR 276 after the live proofs.
- 2026-12-14: Amended by ADR 340.
- 2026-12-21: Finalised by verification. The implementation confirmed the decision, with the deviations recorded in "As built".
