# ADR-374: Lumogis as Home Assistant's conversation agent — speaker principal, one control path, hand off to the phone

**Status:** Finalised
**Created:** 2026-12-22
**Last updated:** 2026-12-23
**Decided by:** exploration (claude-opus-5-5), revised in plan review (two rounds)
**Finalised by:** verification 2026-12-22 (claude-opus-5-5)
**Linear:** LUM-907 (parent LUM-172; with LUM-908)
**Amended by:** [ADR 376](376-lum-1120-speaker-knowledge-boundary.md) (before release: speakers get no household knowledge and no question goes to a phone; the hand-off, read aloud, member speaker switches and per-speaker members are removed; approvals go to every enabled admin; the component checks Assist's Expose list); [ADR 384](384-lum-1111-identified-speaker-answers.md) (the speaker-ID claim is used: an identified member hears their own things); LUM-1149 (before release: a speaker token ends with the admin who made it, as the rule for account-state changes in [ADR 243](243-lum-885-account-state-token-cascade.md) asks; see the last implementation note)

## Context

The household's owner decided the product shape. Home Assistant keeps the microphones, the wake word, speech in both directions and its own fast local matching of exact device commands. Everything it does not match goes to Lumogis as its conversation agent. Lumogis may operate every device except an off-limits list (the front door lock, the alarm, the garage opener, and anything that triggers them), enforced in code. A personal answer asked for at a speaker goes to the owner's phone, and the speaker reads it only after the owner approves on the phone. One non-admin Home Assistant login connects the house, and switching it off hides the house from chat as well.

Three things already shipped shape how it is built. The household Home Assistant connector, its name index and the read tools exist (ADR 373). Write calls in a turn that holds any outside text are forced to Ask and, without an approval step, not run (ADR 372); Home Assistant's own conversation history and Lumogis's earlier answers count as outside text there. And a test Home Assistant records every call that could reach an off-limits device (ADR 371). Lumogis cannot yet tell who is speaking; that comes later and must arrive as a per-turn claim read from Home Assistant state, never from text.

## Decision

Lumogis ships its **own Home Assistant component** (AGPL), a conversation entity that declares **no control feature**, runs no tools and sends each unmatched turn's text, conversation id, satellite, area and (when an add-on is configured) the speaker claim to a Lumogis speaker route. Home Assistant's "prefer handling commands locally" stays on, so exact commands never reach Lumogis and keep working when Lumogis is down.

The component signs in with a token of a **household speaker principal**: one per household, unable to sign in, owning no personal data, not a member. It is not a row in the members table, so no list of people, invite, share or weekly message can ever include it. A speaker turn runs as that principal, under shared and system visibility only, with the request marked as coming from the Home Assistant surface. **Nothing personal can enter a speaker turn**, so nothing personal can be spoken by mistake. House state that reveals a person (presence, phone location, calendars, to-do lists) is not read out at a speaker. Speaker turns use a language model on this computer only. The speaker feature works only while sign-in is on: with sign-in off, anyone on the network could mint a speaker token and operate devices.

When a question needs someone's own data, the speaker turn **hands off the question**, not an answer. Core records a short-lived pending request and notifies the likely members with a content-free push. A member opens it in Lumogis, signed in. Only then is the answer computed as that member and saved as their chat. "Read it aloud at the speaker" makes Core announce that text on the originating satellite through Home Assistant, within a short window. Until Lumogis can tell sensitive categories apart, every personal answer counts as sensitive, so reading it aloud also needs the member's own opt-in.

Device control is one write path over Home Assistant's REST API, behind one pure **off-limits check**: a short positive list of services per domain; every lock and alarm panel entity plus the entities the admin names, readable but never operated; explicit entity targets only (no area, device, floor, label or "all" targets); groups expanded and refused if any member is off-limits; generic and add-on services, scripts and scenes denied (in this release none can be allowed, because a script's reach cannot be verified with a non-admin login and Home Assistant's own reach check fails open); no alarm code ever sent. Switches and covers whose names, device names or room suggest a garage, gate, door lock, strike, siren or opener are off-limits too, including run-together names; names in other languages and generic relays outside such a room are a stated residual that the admin list covers. Home Assistant's Assist exposure is a separate layer for Home Assistant's own voice matching, set in the install guide; it does not limit Lumogis.

The control tool is offered on the speaker route only. Its taint check uses **typed provenance from Lumogis's own saved copy of the voice conversation**: member text is the transcribed utterances, and an earlier Lumogis answer counts as outside text unless its own turn held none. Speaker turns do no automatic document lookup; the model searches shared documents only when it needs to. A control call the check still forces is not run. It becomes a pending request that a signed-in member approves on the phone. This amends ADR 372 for the speaker route only.

The speaker claim is validated, kept with that turn only for the short life of the conversation copy, and used for nothing in this decision.

Switching the house connection off removes the house tools from speaker turns; speakers still answer from shared documents and hand questions off. Revoking the speaker tokens silences them.

## Alternatives Considered

- **Forking or using the community webhook conversation integration:** a fork to maintain, or someone else's name and basic auth in the voice path. It sends only exposed devices. It stays a tool for measuring latency.
- **A token owned by the admin who connected the house:** every speaker turn would run with that admin's personal data in reach.
- **A request context with no account at all:** every part of the chat pipeline keys on an account, and each "no account" branch is a place to get visibility wrong.
- **Computing a personal answer up front for a guessed owner:** needs the speaker identity this decision does not have, and computes a personal answer before anyone has proved who they are.
- **Keeping the taint check as it is, with Home Assistant's history as provenance:** nearly every follow-up command would be forced and not run.
- **Exempting the control tool from the taint check because its arguments are checked against lists:** injected document text could then operate ordinary devices.
- **Controlling through Home Assistant's own Assist tools, or its admin LLM API:** a second control path limited to exposed devices, or an admin credential not offered to voice devices.
- **Approving with a button on the notification:** it can fire from a locked phone.


## Consequences

**Easier:**
- "Nothing personal at a speaker" holds by visibility, whatever the model does.
- One write path and one deny check serve voice now and chat commands later.
- Speaker identity can later shortcut the hand-off for an identified member without changing the rest.
- The same pending-request record serves "read it aloud" and "approve this action".

**Harder:**
- A follow-up command after a knowledge answer or a house read asks on the phone.
- A household with no local model gets only Home Assistant's own exact commands at its speakers.
- A personal answer at a speaker takes a phone unlock, and reading it aloud needs the member's opt-in until sensitive categories can be detected. The short window for reading it aloud starts when the member opens the question, so the push and the unlock do not use it up.
- Once a member opens a handed-off question and asks for the answer, the question counts as that member's own words in their chat, although anyone in earshot of the speaker could have said it. The member sees it, labelled as said at the speaker, before asking. While chat has no tool that acts on a member's own words this guards enough; when commands typed in chat are built, a chat started from a speaker question must treat that question as outside text.
- The component is a maintained artefact that tracks Home Assistant's conversation API.
- A helper or automation that reacts to an allowed device cannot be seen with a non-admin token; the admin must list such helpers as off-limits.

**Future work must know:**
- Speaker turns never run as a member. Speaker identity changes only whose phone is asked, or lets an identified member's answer be computed and spoken under the later speaking rule.
- Provenance on the speaker route comes from Lumogis's own records; what Home Assistant sends as history is never member text.
- The off-limits check is the only way to Home Assistant writes; the read client stays read-only.

## Implementation notes

Settled while building it, against the pinned test Home Assistant (2026.12.3):

- A non-admin Home Assistant user can read the area, device and entity registries over the WebSocket API and `GET /api/config` (the temperature unit), so rooms are fully known. The registry reader opens its own socket so a redirect can never carry the token elsewhere.
- With "prefer handling commands locally" on and no control feature declared, exact commands ("turn on the kitchen light") are answered by Home Assistant and never reach Lumogis; unmatched sentences, including "open the garage" for an entity hidden from Assist, do. So the component declares no control feature, as decided.
- `assist_satellite.announce` works with the non-admin token. When Lumogis is down or slow the component answers "Lumogis isn't answering right now." and exact commands keep working.
- The speaker principal is not a row in the members table; its id is `ha-speakers`, and the request surface is `ha_endpoint` (ADR 162). Its tokens start with `lspk_`, are accepted on exactly two paths, and the feature is refused while sign-in is off.
- "Get my answer" claims the request and opens the member's new chat with the question in the composer; the member sends it. The answer is the ordinary saved chat answer.
- An approved action whose write to Home Assistant timed out is closed as failed, not offered again, because Home Assistant may have run it. An unreachable or refused-auth write puts the request back so it can be tapped again until it expires; every allowed service sets a state, so running one twice changes nothing.
- A second "Read it aloud" tap while the first is still announcing speaks nothing: the first tap reserves the read before calling the speaker and gives it back if the speaker cannot be reached.
- While the registries cannot be read (refused, slow or a dropped connection), the room and device-name rules cannot refuse a generically named relay; the admin's off-limits list covers it. Names in languages other than English and German are the same residual.
- Speaker turns use a model on this computer only. This is narrower than the exploration's "whatever the privacy level allows" and waits for the owner's confirmation (Revisit conditions).
- Not yet measured on real hardware: latency and answer quality with a local 8B model at a real satellite, whether that model reports "waiting on the phone" honestly instead of claiming the action, the phone push and read-aloud on a real satellite. These are the owner's acceptance checks before the issue closes.
- A speaker token works only while its maker exists, is enabled and is an admin, checked on every use. Deleting, demoting or disabling that admin, or handing the account to a new owner's address, ends their tokens in the same transaction; restoring the account does not bring them back, and a password change keeps them. The remaining admins are notified. The scheduler job ends tokens left without such a maker. There is no grace period, because a copy the former admin kept would work through it. The component replaces its token through Home Assistant's Reconfigure step.

## Revisit conditions

- Home Assistant lets a non-admin user read what a script or automation touches: allow scripts with a reach check at allow time and at call time.
- The household's satellites cannot announce: deliver approved answers by continuing the conversation instead.
- Sensitive categories can be detected: let a non-sensitive personal answer be read aloud on approval without the extra opt-in.
- Speaker identity passes the owner tests: let the speaking rule answer an identified member directly.
- Forced control asks become a measured complaint: consider declaring household-system read results as trusted output, or leaving an earlier answer that read outside text out of the next turn's history.
- The owner prefers speaker turns to follow the household's privacy level: let them use an online model where privacy allows.
- Commands typed in Lumogis chat are built: extend the approval step to chat tool calls.
- Home Assistant changes the conversation agent API or the meaning of its control feature with "prefer local".

## Status history
- 2026-12-22: Draft created in exploration
- 2026-12-22: Revised during plan review, round 2 — two consequences stated: a handed-off question becomes the member's own words once they ask for the answer (chat commands must treat it as outside text), and the read-aloud window starts when the member opens the question. Motion, occupancy and camera events are kept from speakers, in line with the existing rule that nothing revealing a person is read out at a speaker
- 2026-12-22: Revised during plan review, round 1 — the speaker account became a principal outside the members table; speaker turns use a local model only (pending the owner's confirmation); no scripts or scenes in this release; the speaker feature needs sign-in on; personal house state is not read at a speaker; the opener rule covers run-together, device and room names; switching the house off keeps knowledge answers; Assist exposure is described as Home Assistant's own layer
- 2026-12-22: Finalised by verification. Implementation confirmed the decision; the implementation notes above record what building it settled.
- 2026-12-22: Amended by ADR 376 before release. The hand-off of questions to a phone and everything that served it no longer apply.
- 2026-12-23: Amended before release (LUM-1149): speaker tokens end with the admin who made them.
