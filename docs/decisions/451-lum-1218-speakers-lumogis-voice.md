# ADR-451: The Home Assistant speakers can answer in Lumogis's voice

**Status:** Finalised
**Created:** 2026-12-27
**Last updated:** 2026-12-27
**Decided by:** plan and plan review (claude-opus-5-6, claude-sonnet-5-6); that the speakers sound like Talk, with Piper as the fallback and for German: the owner
**Finalised by:** verification 2026-12-27 (claude-opus-5-6)
**Linear:** LUM-1218 (with LUM-907, LUM-1042, LUM-1216)

## Context

Talk answers in the household voice from Lumogis's speech container (ADR 375). The Home Assistant speakers get Lumogis's answer as text and read it out in whatever voice Home Assistant has, usually Piper. One assistant, two voices.

A Home Assistant assistant has exactly one text-to-speech engine and no second one when it fails. Home Assistant also stores finished sound on disk by text, language, options and engine, and an engine can't prevent that. The Lumogis voice speaks no German.

## Decision

Lumogis's Home Assistant component offers a text-to-speech entity called **Lumogis**. An admin chooses it for an assistant; nothing changes before.

- **A third path for the speaker token:** `POST /api/v1/house/speak` turns one piece of text into WAV with the household voice. It reads nothing about the house or a member. It refuses a language its voice is known not to speak.
- **The component cuts the answer into pieces** and joins their sound under one header, so a failure in the middle costs only what is still unsaid. The pieces grow only as fast as the sound already made allows, because one kind of speaker drops sound after a gap.
- **Another voice at home takes over** when Lumogis can't speak or doesn't know the language: the voice an assistant of the household uses for that language, else another voice of an engine that an assistant uses. Only Wyoming counts as at home, as in ADR 450, and a Wyoming engine that no assistant uses is never asked: it could be a bridge to an online service that nobody chose for answers. There is no setting for it.
- **A later piece is waited for only while sound is left to play**, so the other voice begins before the speaker runs dry.
- **After a failure Lumogis is left alone for a minute**, but not when it was only busy, refused one piece, or was slow once.
- **Stored sound is given up after every answer that was not spoken as it should be.** The entity adds a marker to the key Home Assistant stores under and changes it then, so a sentence the fallback spoke in an emergency doesn't keep that voice for good.

## Alternatives Considered

- **Ready-made bridges** (a Wyoming or OpenAI-style adapter to the speech container): an extra program, and the container's port, which has no password, open on the network.
- **Cutting in Core and streaming one long answer:** after a break nobody would know what is still unsaid.
- **A setting for the fallback voice:** one more thing to set up, and a way to choose an online voice without noticing.
- **Keeping the voice loaded, or waking it when a question arrives:** memory held all day, or bookkeeping that doesn't help the commands Home Assistant answers itself. To be decided by a measurement at home.
- **A German voice in the same engine:** none is available for the default model.

## Consequences

**Easier:** the phone and the speakers sound the same, with one setting (`TTS_VOICE`) and no new program.

**Harder:** the speakers' voice depends on the Lumogis computer. An outage costs up to two seconds once a minute when the Lumogis computer is off, about three when only its speech service hangs, and up to ten when the service hangs while speaking (answers in the next half minute can then each wait six). Then the other voice speaks. Without an assistant kept on another voice, nothing takes over.

**Limits to know:**
- A Wyoming bridge that itself calls an online service looks local, as in ADR 450. It is only used when an assistant of the household uses it.
- While Talk or another speaker is being served, a long answer can change to the other voice in the middle instead of pausing.
- Home Assistant keeps the sound files that the marker makes useless, until someone runs `tts.clear_cache`. A home that lets speakers read out personal answers must have storing switched off (ADR 384), and then nothing is kept.
- An answer someone interrupts is still made to its end; Home Assistant doesn't tell the engine.
- Core makes one piece at a time for Talk and all speakers together.
- After a restart of Home Assistant, sentences are made anew once.
- When the other voice fails too, Home Assistant may write the message into its own log.

## Revisit conditions

- The first sentence after a break is too slow at home: wake the voice or keep it loaded.
- Home Assistant lets an assistant have a second voice, or an engine keep a sound out of the store: drop our fallback or the marker.
- A German voice for the default model exists.

## Status history
- 2026-12-27: Changed after a second review of the plan, before any release: only an engine that an assistant uses takes over, a later piece is not waited for beyond the sound left, and the other voice's sound is no longer stored a second time.
- 2026-12-27: Finalised by verification. Tried with Home Assistant 2026.12.3 and stand-in voices: chosen in an assistant, German by the other voice, an outage in between, and the same sentence in Lumogis's voice again afterwards. With the real voice on four cloud processors: first sound after 0.9 s for a short sentence and 1.9 s for a long answer, no gap in 15 s of speech. Not yet tried on a real speaker.
