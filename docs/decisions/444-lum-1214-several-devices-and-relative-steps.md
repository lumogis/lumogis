# ADR-444: Several devices and relative steps in one speaker command

**Status:** Finalised
**Created:** 2026-12-27
**Last updated:** 2026-12-28
**Finalised by:** verification 2026-12-27 (claude-opus-5-6)
**Decided by:** the owner (scope), claude-opus-5-6 (design), with critiques by claude-sonnet-5-6
**Tracker:** LUM-1214
**Related:** extends [ADR 374](374-lum-907-ha-conversation-agent.md), [ADR 376](376-lum-1120-speaker-knowledge-boundary.md) and [ADR 427](427-lum-1115-house-questions-by-room.md)

## Context

A speaker command named one device and one value. "Make them darker" and "both" led nowhere, and nobody could see later what a speaker had switched. The model runs on the household's computer and is good at passing words on, but it can't be trusted to pick devices or to know present values.

## Decision

The model passes the person's own words and one action word, such as `dimmer`. Core turns them into devices and into one absolute value per device.

- When in doubt, Lumogis asks. "All the lights" means the room that was named, else the speaker's room. A socket that wasn't called by its name is always asked about, also when it is the only one.
- Words that take something out ("except", "außer") never switch what is left out. Core reads them in the person's own sentence too, because the model may drop them. When it isn't sure, nothing is switched.
- Where Lumogis would ask "which one" and the person's own sentence holds the full name of exactly one device (the longest name wins), that device is taken, with every check. Only when the rest of the sentence is one plain command from a short list of words ("please set ... to 20 percent", with or without "it's too dark in here" before it), the model passed (also as the room) only words of its name, the device can do the action and nothing was asked just before. A second command, "here", "it", "and" or an unknown word asks: a list of dangerous words could never be complete. The model still can't answer a "which one" of the same turn.
- Core remembers for ten minutes, in memory only, which devices it switched or offered, so "them" and "both" work. A question about the house in between clears that. Without that memory, a word such as "make them darker" means the lights of the speaker's room, and "turn them off" asks. The model can't answer a "which one" of the same turn itself.
- A step never switches a light off, and never switches one on while another one asked for is on; groups are taken apart for it. "Brighter" with every light off turns them on.
- Every device goes through the off-limits check alone. The others are still switched, and the speaker names what was left alone, failed or is not known to have worked. Core says this, not the model.
- An approval holds all calls and names every device; a group switched as a whole is shown under its own name. If one of them is no longer allowed at the tap, nothing is switched.
- An approved step never switches on: a light or fan that was turned off since is left out and named. The exception is "brighter" or "faster" asked when all of it was off, which switches it on. A device that is offline by then is also left out and named. When nothing is left, nothing is sent. A value the person said is sent as asked.
- Each command that switched or tried something writes one row for the Activity page, visible to every member and marked as shared, without the sentence and without who asked or approved.

## Alternatives Considered

- **A list of devices as a tool argument:** the model would need every device in its context, and picks badly.
- **Home Assistant's own `brightness_step_pct`:** switches lights on that are off, and a repeated call steps twice.
- **"All the lights" as the whole house, as for questions:** a wrong answer is heard, a wrong command switches.
- **Storing the last devices in the database:** a migration for ten minutes of convenience.

## Consequences

- After a restart, "turn them off" asks again, and "make them darker" means the lights of the speaker's room.
- Exact commands that Home Assistant handles itself never reach Lumogis, so they are neither on Activity nor held by "Ask on the phone first".
- At most 20 devices in one command.
- The word rules know English and German only.

## Revisit conditions

- A household wants colours, "everything in the office", or steps for blinds.

## Testing

- With Gemma 4 12B on a computer without a graphics card, 25 of 26 commands in English and German were right, and nothing outside the meant room was switched. "It's too bright in the office", "make them darker", "both" dimmed both lights each time. The one miss switched nothing.
- Against a real Home Assistant with two dimmable lights the values were read back, with one light off limits and with an approval.
- Three reviews of the code found faults in choosing devices, for example "except the kitchen and the hall" switching the hall. All are repaired and have tests.
- Untried: a real household's speaker and device names.

## Status history

- 2026-12-27: Proposed during planning; revised after two plan reviews
- 2026-12-27: Finalised; verification (claude-opus-5-6) confirmed the decision against the code
- 2026-12-27: Revised after a further review
- 2026-12-28: Revised after a test at home: a full name in an otherwise plain command settles "which one"
