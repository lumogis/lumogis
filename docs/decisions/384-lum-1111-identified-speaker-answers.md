# ADR-384: A speaker answers a person's own questions when it knows their voice and their phone is in the room

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** the household owner (rule 2026-12-22, five choices 2026-12-22 and 2026-12-23); design in planning (two review rounds and a check against the shipped speaker code)
**Finalised by:** verification 2026-12-23 (claude-opus-5-6); the checks on real speakers are still open
**Linear:** LUM-1111 (parent LUM-172)
**Amends:** [ADR 374](374-lum-907-ha-conversation-agent.md) (the speaker-ID claim is now used), [ADR 376](376-lum-1120-speaker-knowledge-boundary.md) (its rule stays as the rule for everyone who is not identified)

## Context

ADR 376 keeps everything Lumogis knows away from speakers, because nobody at a speaker was identified. The owner's rule has a second half: someone the speaker can identify should hear everything they may see, without a category filter and without approving on a phone. A person who wants privacy asks in Lumogis instead.

Two Home Assistant add-ons give the signals. Voxprint compares a voice with enrolled voices. Bermuda estimates which room a phone is in from Bluetooth receivers. Neither is proof: Voxprint says itself that a recording can pass.

## Decision

Core decides who is asking, in code, from two signals that must agree: a voice match and the linked phone in the speaker's room. The pure function `identity.decide` runs a fixed list of checks; the first failure is the logged reason, and any error means "not identified". An identified and live turn runs as that member, with their own visibility, a fixed list of read-only knowledge tools and the same house control as any speaker turn, on a model on this computer. Every other turn runs exactly as ADR 376 describes.

- **Core reads the signals itself** from Home Assistant. The component's claim says which reading belongs to the utterance and adds facts only visible inside Home Assistant. A copied speaker token with an invented claim identifies nobody.
- **One reading identifies one turn**, by a unique database key. The log row is written before the answer.
- **Two keys.** An admin links a member to a Home Assistant person, a phone and a voiceprint. Only the member confirms and turns it on. Changing a link turns it off.
- **A trial comes first**, for the household and for each member: at least 14 days, 20 confirmed entries and the tests. A member who joins later has their own trial while others stay live.
- **History belongs to whoever it was for.** A follow-up by somebody else sees nothing of a personal answer.
- **No sound copies.** Personal answers need Home Assistant's text-to-speech disk cache off.
- **Tested versions only.** A Voxprint version that is not in `TESTED_VOICE_VERSIONS` identifies nobody.
- **The log holds signals and decisions, never a question, an answer or sound,** for 30 days, and only the member sees their own entries.

The owner accepted that a recording, or a very similar voice, can pass while the phone is in the room. That test is recorded and never blocks going live. A real other person passing does.

## Alternatives Considered

- **Trusting the component's claim:** a stolen speaker token would then be enough to hear anyone's documents.
- **Voice alone:** the add-on's own figures and a recording rule it out.
- **Approval on the phone for each answer:** rejected by the owner; it defeats the purpose of a speaker.
- **A filter for sensitive topics:** rejected by the owner; everything or nothing, by person.
- **The admin turns it on for members:** an admin could then make someone else's private things audible.
- **Looking up context before each identified turn, as chat does:** any outside text in a turn sends the next house command to a phone, so "turn on the lamp" would need a tap. The model asks through tools instead.
- **A settings page for the thresholds:** trial evidence only holds for the thresholds it was collected with. They are constants, and loosening one must restart the trials.

## Consequences

- A person needs a Bluetooth receiver in every speaker room and about two weeks before a speaker says anything personal.
- With the stricter score of 0.60, real requests will often fail at first. They get the same fixed sentence as a visitor, and the member sees the reason in their log.
- Everyone in the room hears the answer. Bermuda can count a phone as present for up to about half a minute after it left.
- A Home Assistant admin can fake both signals. For members who turn this on, that weakens the rule that an admin cannot read a member's private things; the guide says so.
- Each Voxprint update stops recognition until its version has been tested and added.
- The component sees new enrolment while it runs. After it is removed and added again it cannot vouch for the time between, so members confirm their voiceprint again.
- There is no separate check that sign-in is on. Speaker tokens cannot be made or used without it.
- Turning the voice source off and on again starts every trial over. Turning the household's trial on pauses everybody without that.

## Implementation notes

- Home Assistant 2026.12.3 rejects a bare `tts: cache: false`. The setting is read from the first platform entry under `tts:` and then counts for every engine; the guide uses a MaryTTS entry that only carries it.
- `last_reported` can be out of date over Home Assistant's REST interface, so the component reports when Bermuda last wrote anything.
- Voxprint's score can arrive after the conversation agent starts. The component waits at most 1.5 seconds for it.
- `house_act` has `runs_as`, so a command from an identified turn is still the household's: same permission, same off-limits list. Voxprint's and Bermuda's entities are off limits to it.
- An approval that comes from an identified turn holds the command and not the sentence, because every admin can read it.
- The message "a speaker answered you" is sent when that turn itself read something. The alert that somebody was taken for another person has its own type, so switching the first off does not silence the second.
- The re-score script (`python -m scripts.speaker_identity_rescore`) shows what other thresholds would have done with the logged entries.
- Checked on a real Home Assistant 2026.12.3 with a stand-in for Voxprint. Real voices, phones and speakers have not been tried.

## Revisit conditions

- The trial shows a false match by a person, or so few matches that people give up: re-score and choose other thresholds.
- Voxprint adds a check for recordings, or a new version.
- Home Assistant offers its own speaker identification.
- The household wants a level between "everything" and "nothing", for example for children.

## Status history
- 2026-12-22: Rule set by the owner; plan written and reviewed
- 2026-12-23: Plan corrected against the shipped speaker code, built and finalised by verification. The owner's tests on real speakers are open and gate going live, not the merge
