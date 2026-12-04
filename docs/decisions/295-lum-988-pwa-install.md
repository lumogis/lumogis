# ADR-295: Make installing Lumogis Web obvious — in-house install prompts, a phone tour step and Phone page, and a locally drawn QR code that prefers the secure address
**Status:** Finalised
**Created:** 2026-11-16
**Last updated:** 2026-11-25 (finalised by /verify-plan --headless)
**Decided by:** /explore (claude-opus-5-5); revised in /review-plan --arbitrate R1 and R2; finalised by /verify-plan --headless
**Linear:** [LUM-988](https://linear.app/lumogis/issue/LUM-988/lumogis-web-make-installing-the-mobile-app-obvious-iphone-install)
**Builds on:** ADR 030 (Lumogis Web PWA), ADR 273 (sign-in on by default), ADR 275 (secure address release), ADR 292 (one tour step list), ADR 242 (per-member client state), ADR 289 (help pages)
**Plan:** `.cursor/plans/LUM-988-pwa-install.plan.md`
**Exploration:** `.cursor/explorations/LUM-988-pwa_install_v2.md` (re-anchors `.cursor/explorations/LUM-988-pwa_install.md`)
**Draft mirror:** `.cursor/adrs/LUM-988-pwa_install.md`

## Context

Lumogis Web is a complete installable PWA (ADR 030), but nothing told anyone it could be installed, so people used it as a web page and expected a separate app. These constraints shaped the options:

- **Plain HTTP by default.** The default install serves plain HTTP on the LAN (`CADDY_DOMAIN=:80`). Chrome offers installation only over HTTPS (`localhost` exempt); service workers and Web Push need a secure context; a Home Screen app stays bound to the origin it was added from.
- **A secure address may exist.** Households can turn one on (LUM-331 / LUM-996, ADR 275): `https://….homes.lumogis.app` with a real certificate. Members read it from `GET /api/v1/secure-address` (`url`, set while registered and the certificate is valid); `pwa/secureAddressCheck.ts` checks whether this device can reach it.
- **Sign-in is on by default** (ADR 273), so the tour reaches the first admin and every invited member. The tour is one step list (ADR 292).
- **iOS has no install API.** Installing is Share → Add to Home Screen, in Safari and, since iOS 16.4, Chrome and Edge. Chromium's `<install>` element and `navigator.install()` are in origin trials only.
- **No LAN address on `localhost`.** On the host machine the address is `http://localhost`, which a phone can't open. Core knows the host's LAN address only on the admin secure-address status, and on a fresh install (secure address off) both `lan_address` and `suggested_address` are `null`.

## Decision

Build the install prompts **in Lumogis Web itself** (`clients/lumogis-web/src/pwa/install/`), with no Core, OpenAPI, env, compose or CSP change.

- **The phone address.** One resolver, `resolvePhoneAddress` (`pwa/install/phoneAddress.ts`), decides which address a phone should use, in this order:
  1. the page's origin when it is https and not loopback (`https://localhost` falls through to step 4);
  2. otherwise the household's secure address when this device can reach it (`findReachableSecureAddress`, shared with the secure-address notice; it accepts only an `https:` host under `.homes.lumogis.app`), with a switch to show the home-network address instead;
  3. otherwise the page's origin when it is not loopback;
  4. otherwise (on `localhost`) an address typed on this device, else, for an admin, the LAN address on the admin secure-address status (`lan_address`, else `suggested_address`) with the page's port.
  - For an admin on `localhost` with no address known, the Phone page asks Core **once per visit** to look for the computer's address (the existing admin `POST /api/v1/admin/secure-address/detect`, as Settings → Home address already does), then re-resolves. Detect records only the last detected address and changes no setting. It is skipped when Core says detection cannot work here (`docker_desktop`, `helper_image_missing`). The tour never detects, and members never do.
  - Under every secure-address QR there is a way out ("If your phone can't open it, use the home network address", a switch or the address field): the reachability check runs on the computer, not the phone.
- **Typed address.** Only home-network hosts a phone could open: an RFC 1918 IPv4 literal, a single-label name, a name ending `.local` or `.home.arpa`, or `https://….homes.lumogis.app`. Loopback, public names, IPv6 literals, link-local, CGNAT/Tailscale and `0.0.0.0` are refused. It is placed only in the Phone page's own QR and text; it is never fetched and never sent to Core.
- **QR code.** Drawn locally from the `qr` encoder's raw matrix (`qr` 0.7.2, exact pin, 4-module quiet zone, medium ECC) as one React `<path>` with literal black on white, at a whole number of pixels per module. It is always lazy-loaded (`PhoneQrLazy`), and a failed chunk renders a note instead of throwing. No SVG string, no `dangerouslySetInnerHTML`, no QR API.
- **Tour step.** "Use Lumogis on your phone" is one entry in `tourSteps()`, before Done, in both flows. It writes nothing but the tour's own completion.
  - On a computer it shows the QR code; on a phone, this browser's Add to Home Screen steps or an **Install Lumogis** button when `beforeinstallprompt` was captured.
  - It is left out inside an installed **phone** app; an installed **desktop** app keeps it, because its job there (a code for the phone) is still valid.
  - Done's secure-address sentence moves into it; Done keeps that sentence when the phone step is left out.
  - On `localhost` with no address known it hands off to the Phone page (**Find my computer's address — this finishes the tour**, the tour's existing handoff).
  - The step list is fixed when the tour opens, so an `appinstalled` mid-tour does not remove the step the person is on.
- **Settings page.** Settings → You → **Phone app** (`/settings/phone`, every member) has the same body plus the editable phone address on `localhost`. Its help links the existing `docs/help.md` § Phones and other devices (no new heading).
- **Account menu.** "Install Lumogis" when a prompt was captured (not in standalone) and "Use on your phone", each shown independently. Phones have no account menu, so the MobileNav **More** sheet gets the Install row.
- **iPhone/iPad sheet.** A bottom sheet (`components/ui/sheet.tsx`) in `AppShell`, opened 3 s after it becomes eligible (iOS browser, not standalone, tour completed). Not on a browser that just ran the tour (a 14-day snooze written on completion), not while the secure-address notice is showing for the same address (one prompt, not two). "Not now" and Escape snooze it 14 days, following "Open the secure address" snoozes it 14 days, "Don't show again" stops it on that device.
- **Invite QR.** Shown on request in the invite dialog. One pure rule (`inviteQrUrl`) picks its link: Core's absolute link unchanged when `LUMOGIS_PUBLIC_ORIGIN` is pinned to a non-loopback origin; otherwise the invite path on the secure address (with a switch to a page- or Core-derived home-network address); otherwise on the page's own https or LAN origin or the admin-prefilled address; **never** on an address typed on this device (it is device-wide, any member can write it and it survives sign-out, so it must not decide where an admin's invite token goes); no QR when nothing works. It carries no second visible copy of the token, also while its code is loading or if it fails to load.
- **Plain HTTP.** When a reachable secure address exists, the install surfaces send the person there ("Open the secure address"; they sign in again there). Otherwise they explain what HTTPS adds and link Settings → Home address (admins) and the remote-access guide.
- **iPhone polish.** A 180×180 opaque `apple-touch-icon` drawn by the existing `scripts/generate-pwa-icons.py`, `apple-mobile-web-app-status-bar-style`, and each manifest icon as two entries, `"any"` and `"maskable"` (the same full-bleed file), replacing the combined `"any maskable"`.
- **Device keys.** `lumogis:install-sheet` and `lumogis:phone-address` are device facts that sign-out keeps (classified in `tests/auth/storageInventory.test.ts`). The secure-address notice's dismissal key moved, unchanged, to `pwa/secureAddressDismissal.ts`.

## Alternatives Considered

- **`@khmyznikov/pwa-install` web component:** Lit plus about 39 kB, and the Lumogis cases would still be ours.
- **Hosted install-prompt services and QR image APIs:** they send household data, including invite tokens, off the box.
- **`qrcode`:** dependency weight. `uqr` is an equal alternative to `qr`.
- **QR of the origin, or a typed loopback address only (the 2026-11-16 decision):** it sends phones to the plain address even when a working secure address exists.
- **A read-only admin prefill without detect (the 2026-11-24 decision):** empty on exactly the fresh install this work is for.
- **A member-readable LAN-address endpoint:** it would publish the household's LAN IP to every member.
- **No tour step; a chat zero-state link instead (the 2026-11-16 decision):** built for a sign-in-off default that no longer exists.
- **Adopting `<install>` / `navigator.install()` now:** origin trial, Chromium only.
- **HTTPS on the LAN by default:** separate work (LUM-331 keeps it opt-in).
- **A new PNG codec in Node for the 180 icon:** the existing Pillow generator draws it.

Full analysis: `.cursor/explorations/LUM-988-pwa_install_v2.md`.

## Consequences

**Easier:**
- Every member is told that Lumogis is an app and how to get it: the tour, the iPhone sheet, the account menu and the Phone page.
- Phones land where it works: at the secure address when one exists, so installing, notifications, offline use and voice all work there.
- Future changes stay inside the module: HTTPS by default, a relay, or a shipped `<install>` element change what `resolvePhoneAddress` and `installStore` return, with no UI change.

**Harder / known limits:**
- Two more device stores; sign-out must keep them; they hold no account data.
- iOS browser detection reads the user agent; it lives in one tested pure function (`detectPlatform`).
- The secure-address order depends on LUM-331's `SecureAddressPublic.url` contract staying stable.
- Safari cannot tell that Lumogis is already on the Home Screen, so the sheet can reappear in Safari after its snooze ("Already added it? Tap Don't show again.").
- Chrome on Android offers Install only at a secure address; at the plain address it adds a shortcut that opens in Chrome.
- A loopback `LUMOGIS_PUBLIC_ORIGIN` pin breaks sign-in at a typed or prefilled address (the copy hedges it); a port forward can make the prefill's port wrong (correctable in the form).
- The sheet yields to the notice by its dismissal key, so someone who never dismisses the notice never sees the sheet on a plain-HTTP iPhone with a working secure address.
- A Tailscale or public address cannot be typed on `localhost`; such households open Lumogis at that origin, which steps 1 and 3 use.
- The full-bleed icon doubles as maskable; the L's corners clip about 13 px on a circle mask (note in `generate-pwa-icons.py`).
- Lumogis Web's "all JS" bundle budget was already over before this chunk and grew by the 7 KB QR chunk; the entry is at its 400 KB budget (note in `scripts/check-bundle-budget.mjs`).

**Future chunks must know:**
- The Phone page is where future phone features go (LUM-978's Shortcut / capture token), as a second `<PageSection>`, not a second "Devices" page.
- The tour's phone step is one `tourSteps()` entry (`key: "phone"`, immediately before `done`) and must keep writing nothing.
- `resolvePhoneAddress` is the only place that picks a phone address, and `findReachableSecureAddress` the only fetch-then-probe sequence. Reuse them.
- Nothing that carries a credential or token may read `lumogis:phone-address`.
- No `dangerouslySetInnerHTML` in `src` (enforced by `tests/design/pageBodyRatchet.test.ts`).

## Implementation notes (as built)

- Implemented in `clients/lumogis-web/` only; `git diff -- orchestrator/ docker/caddy/Caddyfile .env.example docker-compose.yml docker/release/` is empty.
- As-built refinements over the draft: device keys use the `lumogis:` colon convention (draft: `lumogis.installSheet` / `lumogis.phoneAddress`); icons are split into `"any"` and `"maskable"` entries (draft: `"any"` only); the desktop installed app keeps the phone step (R1); Done keeps its secure-address line without the phone step (R2); help reuses `## Phones and other devices` (R3); `inviteQrUrl` also rebases onto a non-loopback https page origin (page-derived, same trust as the LAN origin); typed IPv6 literals are refused.

## Revisit conditions

- **Chrome stable ships the `<install>` element or `navigator.install()`:** move `installStore` to it (in-code note in `installStore.ts`).
- **WebKit ships an install API on iOS:** replace the instruction sheet with a button.
- **HTTPS becomes the Docker-track default** (LUM-331): drop the plain-HTTP branches of the copy.
- **LUM-331's public `url` contract changes** (for example it returns a URL before the certificate is valid): re-check step 2 of the phone-address order.
- **`POST …/detect` starts changing settings:** the Phone page must stop calling it.
- **Sign-in-off installs become common again:** reconsider a first-run entry outside the tour.
- **A store-listed native shell** (LUM-988 "Later") ships: point the sheet at the listing.

## Status history
- 2026-11-16: Draft created by /explore
- 2026-11-24: Revised by /explore (re-anchored to `cycle/2`): tour step replaces the zero-state link; QR and plain-HTTP handling prefer a reachable secure address.
- 2026-11-25: Revised during /review-plan --arbitrate R1: the Phone page detects once for an admin on `localhost`; tour handoff; a way out under every secure-address QR; both account-menu items plus a More-sheet row; the sheet gives way to the notice; one pure invite-QR rule.
- 2026-11-25: Revised during /review-plan --arbitrate R2: the invite QR never uses a typed address; a typed address must be a home-network address.
- 2026-11-25: Finalised by /verify-plan --headless — implementation confirmed the decision, with the as-built refinements under Implementation notes.
