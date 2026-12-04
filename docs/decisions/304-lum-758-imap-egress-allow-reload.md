# ADR-304: The Layer-2 allow file applies itself
**Status:** Finalised
**Created:** 2026-07-31
**Last updated:** 2026-12-03
**Decided by:** claude-opus-5 (`/explore` LUM-758); corrected at /create-plan and review; finalised by /verify-plan (claude-opus-5-5)
**Linear:** [LUM-758](https://linear.app/lumogis/issue/LUM-758) (parent LUM-625)
**Plan:** `.cursor/plans/archived/LUM-758-imap-egress-allow-reload.plan.md`
**Exploration:** `.cursor/explorations/archived/LUM-758-imap-egress-allow-reload.md`
**Draft mirror:** `.cursor/adrs/LUM-758-imap-egress-allow-reload.md`
**Extends:** [ADR 178](178-lum-625-email-imap-egress-containment.md) (closes its "dynamic reload" revisit condition)

## Context

On a Layer-2 deployment (Docker + `LUMOGIS_IMAP_EGRESS_PROXY`), a household member who adds a mailbox completes a flow that looks finished and then does not sync. `email_egress_acl` regenerates the Squid allow file in the background, but Squid does not read it until an operator runs `squid -k reconfigure`. Adding a mailbox is a two-party operation and nothing says so; onboarding is the worst instance, since a new household's first action fails this way.

ADR 178 anticipated this, listing *"a dynamic Core-push reload control plane"* under Revisit conditions and calling it *"the deferred half of ADR-174 deviation #3."* It is unbuilt work, not a security decision — and the trigger it named (*"proves too manual"*) is met at one member, once.

The manual step is not buying containment. Core already **writes** the allow file (`write_allow_file`, atomic `os.replace` into the mounted dir), so it controls the contents; the operator gates only when they take effect. Against a fully-compromised Core, ADR 178 already concedes the layer is bypassable. Against hostile input, `compute_allow_hosts` and `revalidate_imap_host` apply regardless of who reloads. What the step genuinely buys is a human noticing the egress surface widen — a weak audit property, currently priced at "no member can add their own mailbox."

## Decision

The proxy applies its own allow file. Its existing entrypoint gains a background loop that detects a **content** change to the allow directory, checks that Squid can still read every file its config references, and only then signals Squid to reload.

*Corrected 2026-07-31 against the pinned image.* This paragraph originally read *"validates with `squid -k parse`, and only then runs `squid -k reconfigure`."* **Both halves were wrong**, and both were found by probing `jacobalberty/squid@sha256:559a8dd…` (Squid 4.15) rather than by reasoning:

- **`squid -k reconfigure` cannot work here.** Squid reads its pid file and refuses to signal a *"unreasonably small PID value: 1"* — and because the entrypoint ends in `exec squid`, Squid **is** PID 1. It fails with `FATAL: Bad PID file`. The working mechanism is `kill -HUP`, sent to a PID resolved from `/proc` rather than hardcoded, so that adding `init: true` to the compose service can never redirect the signal to an init shim.
- **`squid -k parse` always exits 0** — including with an allow file missing. Gating a reload on its exit status would have been precisely the failure this ADR warns about two paragraphs below: a check that reports nothing wrong while checking nothing. The gate greps its **output** for `ERROR` instead.
  *Implementation deviated (recorded 2026-12-03 by /verify-plan):* "always exits 0" is true for a **missing allow file** but not for a **malformed directive**, which exits 1 and prints no `ERROR` line. An output-only gate would have let an unloadable config through and taken the shared proxy down on the next mailbox add. The shipped gate (`config_readable` in `docker/egress-proxy/entrypoint.sh`) requires **both** a zero exit **and** no `ERROR` line; `test_gate_rejects_a_nonzero_exit_with_no_error_line` and `test_gate_needs_both_signals_to_pass` pin it.
- **`parse` does not validate allow-file contents at all** (a line of `!!! garbage !!!` parses clean), so the gate's honest scope is "a referenced file is missing or unreadable". Content validity remains Core's job via `compute_allow_hosts` / `revalidate_imap_host`.

Proof the mechanism works end to end: with the allow file listing host A, a request to host B is refused **403**; after rewriting the file to host B and signalling, the same request reaches **503** (the ACL now permits it; DNS then fails). That 403→503 flip is the ACL being re-read with no restart and no operator.

**The trigger is the file, not a clock and not a message.** The allow file is written at the exact moment a member finishes setup, so a watch on it is event-driven.

*A justification withdrawn (2026-07-31).* An earlier draft argued for a watch because *"Core issues no command to the proxy."* That property is largely illusory once the guard auto-applies at all — a compromised Core can get its list applied by writing the file and waiting. The sound arguments are duller: **a notification can be lost, a file cannot** (a poke that fails while the proxy restarts leaves the list silently unapplied; with a watch the file *is* the state, so the guard converges regardless), and there is no channel to build, secure, or have fail quietly.

Rejected in favour of this: a watcher **sidecar** (a new Docker service and PID-namespace sharing, for no capability Option 1 lacks) and an **`external_acl_type` helper** (the most correct shape, but it rewrites ACL evaluation inside a `squid.conf` shared with LUM-618 community containment, whose source-scoping a prior review flagged as P0-if-lost).

## Consequences

**Easier.** A member can add a mailbox and have it work. The setup flow stops promising autonomy it cannot deliver. No new container, no image change, no edit to the shared `squid.conf`.

**Harder — and these are the sharp edges.**

*The watcher must key on `moved_to`, not `close_write` — if it uses inotify at all.* Core writes via atomic rename, so `close_write` never fires for it. Almost every published recipe uses `close_write`; one built that way would look correct, pass a hand test where someone edits the file in place, and never fire in production. **Moot as implemented:** the pinned image has no `inotifywait` (nor `python3`, nor `curl`; `sha256sum` and `bash` are present), so the loop polls. The trap is recorded for anyone who later switches to inotify.

*Polling must compare content, not mtime — and must ignore the writer's temp file.* `write_allow_file` creates `<name>.txt.tmp.<pid>` **inside the watched directory** before renaming it into place. A digest over `*` would hash that temp file, so every write would register two changes (temp appears, temp vanishes) and reload Squid **even when the resulting bytes are identical** — multiplying exactly the SSL-context churn described below, and turning the "only on real change" property into a lie. The digest globs `*.txt`. Both reviewers raised this independently; one reproduced it.

*A dead watcher must not be silent.* The container healthcheck is a TCP connect to 3128, which stays green whether or not the loop is alive — so a crashed watcher would restore the original bug (setup looks finished, nothing syncs) with nothing to show for it. The loop is supervised and respawned, touches a heartbeat file, and the healthcheck asserts the heartbeat is fresh.

*An escape hatch must not lie.* `LUMOGIS_EGRESS_ALLOW_WATCH=0` restores the operator-reload requirement, so **Core reads the same variable** and reports `new_mailbox_needs_operator` accordingly. If only the proxy honoured it, setup would go on promising a sync that never happens — strictly worse than the bug being fixed.

*Reload is not free.* Squid frees and recreates its SSL context on reconfigure, with known bugs around spliced connections. Reconfiguring only on actual change — never on a bare timer — keeps this rare. Since LUM-633, a disrupted mid-fetch clears health rather than raising a false error, so a blip does not produce a misleading banner.

*The audit property changes hands, deliberately.* Widening the egress surface no longer passes through a human. **Decided:** admins are **informed, never asked to approve** — the person adding a mailbox is an authenticated member adding their own host, already SSRF-validated, and gating a routine action trains reflexive approval. Both a **log** and a **notification** are emitted: the log records the delta (`added` / `removed`, not today's bare counts), and an `INFORMATIONAL` notification goes to admins **only when the surface widens**, never on removal, never to the actor (except a sole admin, who gets a receipt), and once per regeneration that adds a host. *Implementation note (2026-12-03):* there is no debounce; regenerations are serialised by `_REGEN_LOCK`, and a per-hour dedup window is the mitigation if repeated widening is ever observed. The narrower trigger is what keeps a per-mailbox message from becoming something people mute.

**Future chunks must know.** This is **one of two gates**. The in-process ceiling (`tethered.activate(locked=True)`) bakes its allowlist at boot and still needs a **Core restart** for a new mailbox — **LUM-636**. On a deployment running both, this decision alone does not deliver the user story.

**Decided: ship this alone anyway.** The two are different risk profiles, and bundling penalises the safe one — this is a loop in a container entrypoint, while LUM-636 must re-`activate()` a *locked* policy without weakening tamper-resistance. Proxy-on/ceiling-off is also likely the more common hardened configuration, since the reference manual states that deployments using web-search, arbitrary feeds, web-push or multi-user CalDAV *"must add those hosts… or leave the ceiling off."* **The condition attached:** setup must detect the ceiling case specifically and say so **before** the member finishes, so a proxy+ceiling deployment is told rather than left guessing.

## Revisit conditions

- **If per-request allowlist dynamism is ever needed** for another reason, Option 3 (`external_acl_type`) is the escape hatch — revisit rather than bolting it onto a reload loop.
- **If reconfigure proves disruptive to in-flight IMAP tunnels** in practice, the balance shifts toward Option 3 despite its blast radius.
- **If the widening notification becomes something admins mute**, the trigger is already as narrow as it can usefully be (widening only, admins only, not the actor, one per regeneration that adds a host) — so the next move is to reconsider whether a notification is the right surface at all, not to narrow it further.
- **If a second connector gains an allow file**, factor the watcher rather than copying it — the second copy is where these drift.

## Status history
- 2026-07-31: Draft created by `/explore` (LUM-758)
- 2026-07-31: Three open questions decided — ship alone (with a setup-time warning for the ceiling case); the trigger is the file, not a clock or a message; admins informed via both a delta log and a widening-only notification, never asked to approve.
- 2026-07-31: **Decision paragraph corrected against the pinned image** — `squid -k reconfigure` cannot signal PID 1, and `squid -k parse` always exits 0, so neither mechanism worked as originally written. Four further sharp edges added (temp-file digest race, watcher-death detection, the escape-hatch pairing, and the recipient rule), all raised by the fable-5 / sonnet-5 review round; see `.cursor/reviews/LUM-758-imap-egress-allow-reload/arbitration.md`. The notification's recipient rule gained an explicit sole-admin fallback: excluding the actor would otherwise mean a one-admin household is told nothing at all, silently forfeiting the audit property this ADR's security argument rests on.
- 2026-12-03: Finalised by /verify-plan — implementation confirmed the decision, with two recorded deviations: the reload gate requires a zero exit **and** no `ERROR` line (a malformed directive exits 1 silently), and the widening notification has no debounce (one per regeneration that adds a host). A failed reload does not advance the stored digest, so it retries every tick and stops the heartbeat after `MAX_RELOAD_FAILURES` (5), turning the container unhealthy. Live proof on 2026-12-03: `make egress-imap-test` 7 passed, including `test_watcher_applies_a_new_host_with_no_operator_action` and `test_byte_identical_rewrite_does_not_reload` against the pinned image. Finalised copy at `docs/decisions/304-lum-758-imap-egress-allow-reload.md`.
