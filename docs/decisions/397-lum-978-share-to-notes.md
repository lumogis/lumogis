# ADR-397: Sharing to Notes from phones and browsers: a key that can only add notes, and a question before anything is saved

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-26
**Decided by:** as-shipped implementation (retrospective); the question before saving was confirmed by the product owner on 2026-12-23
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Relates:** [ADR 017](017-mcp-token-user-map.md) and [ADR 130](130-lum-527-mcp-token-scope-selection.md) (adds a scope that is not an MCP scope, and the first use of `expires_at`), [ADR 326](326-lum-977-notes-page-device-first-editor.md) (filled-in links to Notes now ask first), [ADR 295](295-lum-988-pwa-install.md) (the Phone app page carries the instructions)

## Context

Notes could only be shared to as text or a link, and only from an installed app on Android. iPhone browsers have no share target, and nothing long-lived could sign in to the notes API from outside the app. This record was written after the build. The ticket was meant to go through planning, but there was no plan, no plan review and no earlier decision record.

## Decision

**One tap from the phone or browser, with the least access that works.**

1. **iPhone: an Apple Shortcut with a phone key.** A phone key is an `lmcp_` token with the scope `capture:write`. It is accepted on exactly two requests: `POST /api/v1/captures` and `POST /api/v1/captures/{id}/attachments`. Everywhere else, `/mcp` and the speaker routes included, it is refused.
   - It adds to its owner's own notes only. `destination: family` answers 403 `own_notes_only`.
   - It adds photos only. Any other file answers 415 `photos_only`.
   - It ends after 365 days, cannot be combined with another scope, and is limited to 60 requests a minute per key.
   - It is checked with sign-in off as well, so a revoked key stops working at once.
2. **The Shortcut is built from source** (`clients/apple-shortcut/build_shortcut.py`), so its contents can be read and tested. Apple only lets a Mac sign it.
3. **Android: the installed app takes shares by `POST`, photos included.** The service worker keeps the share on the phone, so nothing is lost while Lumogis cannot be reached. The page turns it into a note with one device transaction.
4. **Computers: a bookmark** that opens Notes with the page's link, title and selected text.
5. **Nothing sent from outside becomes a note without a tap.** The Android share address and `/capture?title=&text=&url=` show **Save this to your notes?** with **Save note** and **Don't save**. Any website can send a visitor's browser to either address, and the request looks the same as a real share. The Shortcut saves without this question, because its key proves who sent it.
6. **A share belongs to the member who was signed in when it arrived.** Another member never sees it. One that arrived signed out is offered to whoever signs in next.

## Alternatives considered

- **Save a share without a tap:** the original wish. Not kept, because a website could then write notes, and those reach chat.
- **Use an existing AI app key, or a normal sign-in, in the Shortcut:** not chosen. Both reach far more than notes, and a Shortcut is easy to pass on by accident with the key inside.
- **A key without an end date, as AI app keys have:** not chosen, because a phone can be lost.
- **PDFs and recordings from the share menu:** not chosen for this version. Notes take photos, and documents have their own upload.
- **A native iPhone app:** out of proportion for this.

## Consequences

**Easier:** a further capture-only client can use the same key and the same two requests.

**Harder:** the Shortcut has to be signed by hand on a Mac after each change to it.

**Known limits**
- Sharing a Shortcut that is already set up can pass on its key. The guide says so; the remedy is to revoke the key.
- The Shortcut cannot show its own message when Lumogis cannot be reached. The iPhone shows its own error.
- Reading the pages behind saved links is limited per member, not per key.

**Future work must keep**
- A new route is closed to phone keys unless it is added on purpose in `orchestrator/auth.py`. A new field on creating a note that reaches beyond the owner's own notes needs a refusal for phone keys. This happened once during the build, when notes gained a Family destination.
- A new way to fill in a note from an address must ask before it saves.

## Revisit conditions

- Safari on iPhone supports a web share target.
- Members want PDFs or recordings from the share menu.
- The yearly renewal of keys turns out to be a nuisance.

## Testing retrospective

- Server: `orchestrator/tests/test_capture_tokens.py` covers the key; `orchestrator/tests/test_apple_shortcut.py` runs the built Shortcut's steps against the real routes.
- Web: `tests/pwa/shareTarget.test.ts`, `tests/features/install/ShareSections.test.tsx` and `tests/features/capture/CapturePage.test.tsx`.
- The full server unit suite and the web suite passed. In a real Chromium with a built app: a share with two photos, a share with the server down, a post from another website, discarding, and the bookmark while signed out.
- **Not tested:** a real iPhone or Android phone, the signed Shortcut, and the changed browser test PM6 in `tests/e2e/capture_notes.spec.ts`, which needs a running Lumogis.

## Tracker linkage

- LUM-978. It stays open for signing the Shortcut and for the checks on real phones.

## Status history

- 2026-12-23: Finalised by retrospective.
- 2026-12-26: Amended after a further code review. The bookmark puts its words behind a `#` (`/capture#url=&title=&text=`) instead of a `?`: they reach no server log, and a long selection no longer exceeds a server's limit on addresses. A share of photos that finds no room on the device stays waiting. The guide tells iPhone users to use the secure address, because an `http://` address sends the key and the note unencrypted and may belong to another device in another network. Also corrected: sign-in is always on since [ADR 383](383-lum-31-always-require-sign-in.md), so "checked with sign-in off as well" no longer applies, and the bookmark was tried in Chromium only, not in Safari or Firefox.

## Amendments

* **2026-12-23:** Sign-in can no longer be switched off ([ADR 383](383-lum-31-always-require-sign-in.md)), so point 1's "checked with sign-in off as well" no longer has a case.
* **2026-12-23:** The Shortcut sorts what was shared item by item, so photos shared together with a link or words are saved in one note with both; before, it sent only one of the two and said "Saved". An item with a link is still never asked for its images. Not tried on an iPhone. The Android share already kept both.
