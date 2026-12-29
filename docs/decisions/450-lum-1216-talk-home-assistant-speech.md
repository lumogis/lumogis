# ADR-450: Talk may use the speech recognition of the household's Home Assistant

**Status:** Finalised
**Created:** 2026-12-27
**Last updated:** 2026-12-27
**Decided by:** plan and plan review (claude-opus-5-6, claude-sonnet-5-6); that Talk uses Home Assistant's recognition: the owner
**Finalised by:** verification 2026-12-27 (claude-opus-5-6)
**Linear:** LUM-1216 (with LUM-1213, LUM-1217)

## Context

Talk understands people through the small speech model Lumogis runs itself (ADR 277). At the owner's home that model got half of the real questions right, while the Home Assistant speakers, with a large model on a graphics card, understood the same person well. A second large model on the same card would not fit beside the chat model.

Home Assistant turns a recording into text for any signed-in user, without answering or switching anything. But the engine behind it can be an online service, and Core can't see how good it is: which model an engine runs is told only to an administrator, and Lumogis asks for a user who is not one.

## Decision

An admin can switch on **Talk uses Home Assistant's speech recognition**. Core then sends the recording of a Talk question to Home Assistant's `POST /api/stt/{engine}` and uses the text that comes back. Whenever that gives no usable answer within about ten seconds, Lumogis's own model transcribes, in the same request.

- **Off at first**, because on a small computer Home Assistant's recognition is often weaker, or knows only fixed commands.
- **The engine is the one a voice assistant of the household already uses**, the preferred assistant first, with that assistant's language. There is no picker.
- **The switch belongs to one connection:** a Home Assistant connected anew starts with it off.
- **Only an engine of the Wyoming integration counts as local.** Every other integration is refused, known or not, so a new online one is refused too.
- **The saved Home Assistant address has to be on the home network**, stricter than for models at home: a host an operator listed for models (`EMAIL_LLM_ALLOWLIST`) doesn't count. An address of Home Assistant Cloud, a proxy or a Tailscale network gets no recordings. The address is looked up before every recording, which then goes to exactly the address that was checked.
- **Only Talk's recordings go there** (16 kHz, mono, 16 bit WAV). Dictate records another format, and voice notes never leave Core's own engine.
- The settings page says which assistant is used, or why none is.

## Alternatives Considered

- **On by itself when a local engine exists:** some homes would be understood worse and not know why.
- **Connecting straight to the speech server behind Home Assistant:** another address to set up and to open in a firewall; Home Assistant already has the way in.
- **Running a whole assistant turn in Home Assistant and stopping after the text:** more rights and more ways to go wrong; that command can also answer.
- **Allowing online engines behind a confirmation:** nobody asked; members' voices would leave the home on one admin's click.
- **An administrator's token, to read the model names:** far more rights than the names are worth.

## Consequences

**Easier:** a home with a good speech model for its speakers uses it for Talk too, with no second model in memory.

**Harder:** Talk depends on a second system. A Home Assistant that doesn't answer costs one slow turn, then is left alone for a minute. Lumogis's own engine isn't kept warm meanwhile.

**Limits to know:**
- A Wyoming bridge that itself calls an online service looks local. The household set it up for its speakers, and the guide says so.
- The assistant's language applies to every member.
- A command-only engine is recognised by its usual name only (Speech-to-Phrase).

## Revisit conditions

- Home Assistant tells a user who is not an administrator which model runs: switch on by itself where it is a large one.
- Dictate records WAV, or Core can convert: use the same way there.
- Lumogis runs a large model itself (LUM-1217): decide which goes first.

## Status history
- 2026-12-27: Finalised by verification. Tried against Home Assistant 2026.12.3 with a user who is not an administrator and a made-up speech engine: the assistants and the engine's integration can be read, the samples have to be sent without the WAV header, and a wrong language is refused.
- 2026-12-27: Amended after a review of the finished code: recordings go only to the address that was checked, without the list for models; the switch is taken back when a connection is made anew.
