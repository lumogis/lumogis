# ADR-375: Voice mode in Lumogis Web: the loop in the browser, a home voice in the speech container

**Status:** Finalised
**Created:** 2026-12-22
**Last updated:** 2026-12-27
**Decided by:** exploration (claude-opus-5-5), revised in plan review (two rounds)
**Finalised by:** verification 2026-12-22 (claude-opus-5-5)
**Linear:** LUM-1042

## Context

Lumogis Web has dictation through the household's own speech-to-text container (Speaches) and Read aloud with the device's own voices, but no spoken answers from home and no hands-free conversation. LUM-1042 asks for a voice mode in the chat: listen, answer out loud, listen again, interrupt by speaking or tapping, saved as a normal chat, with speech turned into text and back at home and nothing online on "Local only". The constraints: no new Docker service unless justified, no new outbound host, no weaker content-security policy, a one-process Core, CPU-only home machines, and phones that reach the microphone only at the secure address. An earlier draft (2026-04-10) proposed a separate voice-companion service with a wake word; wake word and always-on listening belong elsewhere, and the house speakers go through Home Assistant.

## Decision

Voice mode runs in Lumogis Web. The browser detects turns itself (energy end-pointing in a same-origin AudioWorklet to start; Silero in the browser is the upgrade if that misfires), sends each utterance to the existing transcribe route, and sends the text as an ordinary chat turn with a `voice` flag that asks for short spoken-style answers. It cuts the streamed answer into sentences and asks Core for each one through a new `POST /api/v1/voice/speak`. Core serves that through a new `TextToSpeech` port and a Speaches adapter on the speech container that already runs, which gains a text-to-speech model (Kokoro by default, Piper voices by configuration for other languages) installed by Core the same way as the speech-to-text model. Interrupting stops playback, drops queued sentences and stops the answer like the Stop button. Without a voice model, voice mode speaks with an on-device voice only. This supersedes the 2026-04-10 draft for the in-app voice mode.

Decisions that shape the contract:

- **No online voice.** Text-to-speech goes only to a LAN host, with no setting that allows a remote one. The check refuses public addresses and multi-label names; a local name or private address resolves wherever the household's network sends it, so this is a rule the operator keeps, backed by the check, not a proof; the fallback is an on-device voice the browser reports as local. That report is the browser's claim, not something Lumogis can enforce. Any later online voice asks the privacy level for online AI on every request.
- **Off until the operator turns it on.** The code default for text-to-speech is off; the Release settings file turns it on for new installs only once the voice's memory and disk use have been measured within the stated limits; until then the setting ships commented out. An update never adds a download or memory use by itself.
- **Speech-to-text installs first.** The voice model installs only once the speech-to-text model has settled, whatever its result, so dictation works first and a broken speech-to-text setting does not hold the voice back.
- **One status surface.** The member's shell state says whether the home voice is available; there is no separate voice status route.
- **A bad voice setting does not stop Core.** It switches the home voice off with one error line and shows as failed in diagnostics; chat, library and notes keep working. (Speech-to-text keeps its stricter start-up check.)
- **One player.** Opening voice mode stops Read aloud, and starting Read aloud closes voice mode. The voice-mode sheet is modal.
- **Ending is not stopping.** Ending voice mode releases the microphone and stops speech, but the answer keeps arriving as text; interrupting within voice mode stops the answer like Stop.
- **Tap to interrupt until proven.** Interrupting by speaking is switched on per platform only after a check on real speakers shows the device does not hear its own voice; everywhere else it is a tap. An echo guard and a switch back to tap stay on even where speaking is allowed. In both modes the microphone stays deaf for a moment after Lumogis stops speaking, and anything heard just after that which repeats what Lumogis said is dropped.
- **A spoken interrupt is final.** Interrupting by speaking stops the answer at once, before the words are checked; a cough that passes the detector ends a good answer. Accepted because tap is the default and a platform keeps speaking interrupts only if a noisy-room check shows this is rare; pausing and resuming instead is the known fix if it is not.
- **Web search stays visible.** While voice mode is open it shows whether the chat searches the web and lets the member turn that off.
- **Settings stay out of the log.** A bad voice setting is logged once, by name, never by value; no speech service address is logged with its credentials.
- **Noise is not a question.** Utterances with too little voiced sound, and the short phrases the transcriber is known to invent on noise, are not sent as chat turns.
- **One synthesis at a time per household.** The household trust model accepts that one member's speech can make another wait.

## Alternatives Considered

- Speaches's realtime streaming API proxied by Core: a second model caller inside a keyless container and a long-lived socket in a one-process Core; kept only as the answer if per-sentence latency fails.
- A separate voice-companion service (Pipecat, LiveKit or similar): a new service and transport for a wake-word design this decision excludes.
- The browser's built-in speech recognition: it sends audio to the browser vendor.
- Text-to-speech inside the Core process: adds a GPL phonemiser and synthesis load to Core while the speech container already does it.
- A separate Kokoro server container, or newer small voice models not yet in Speaches: a second speech container, or too little evidence.
- An online voice: not built by default; if added, it is used only when the privacy level allows online AI.

## Consequences

**Easier:** a spoken turn is an ordinary chat turn, so tools, document lookup, web search, Projects, privacy levels and saving behave the same in voice and text. The speech container serves both directions, so the Release install gains settings and one model download from a host it already contacts, not a service. Spoken briefings and a server voice for Read aloud can reuse the same port and route.

**Harder:** turn detection and echo handling live in browser code and depend on browser audio behaviour (iPhone Safari's echo-cancelled capture is known to crackle during playback, so on iPhone and iPad the microphone is closed while Lumogis thinks and speaks, and what is said in the second or so until it is open again is lost); interrupting by speaking starts as tap-only and is enabled per platform as each is checked. First audio on a CPU-only machine lags the end of speech by the transcription, the first sentence of the answer and one synthesis.

**Future work must know:** replacing the speech container for speech-to-text (in-process recognition) must keep it, or another adapter, for text-to-speech. A streaming audio route can be added beside the per-sentence route without changing the Web state machine. Any online voice adapter must ask the privacy level for online AI on every request and fall back to the home voice.

## Revisit conditions

- First audible word lags the end of speech by more than about 4 s on the reference home machine with the default local model: revisit streaming audio (Speaches realtime or a socket route).
- Energy end-pointing fails the plan's stated noise threshold: move to Silero in the browser and add `'wasm-unsafe-eval'` to `script-src`.
- In-process speech recognition replaces the speech container: decide where text-to-speech goes in the same change.
- Speaches drops Kokoro or Piper, or a clearly better small CPU voice model enters its registry: swap the model setting, not the design.
- Browsers ship on-device speech recognition that provably stays on the device: revisit browser-only listening.

## Status history

- 2026-12-22: Draft created in exploration (LUM-1042); supersedes the 2026-04-10 voice-companion draft for the in-app voice mode
- 2026-12-22: Revised during plan review, round 1 — the plan's contract decisions recorded (no online voice, off by default in code, install order, one status surface, one player, ending is not stopping); a bad voice setting now switches the voice off instead of stopping Core; interrupting by speaking starts as tap-only per platform until proven, with an echo guard; noise and known transcriber inventions are not sent
- 2026-12-22: Revised during plan review, round 2 — the Release file turns the voice on only after its memory and disk use were measured; a deaf moment and an echo check after Lumogis stops speaking, in both interrupt modes; a spoken interrupt is final, with its cost and the noisy-room check recorded; web search shown in voice mode; the local-network rule described as a configuration rule backed by a check; settings and credentials kept out of the log
- 2026-12-22: Finalised by verification. Implementation confirmed the decision. Settled while building it: on a CPU-only 8 GiB machine the default Kokoro voice (full precision) adds about 494 MB to the speech container's memory and takes 338 MB on disk (the download cache keeps a second copy while the volume lives), within the stated limits, so the Release settings file turns spoken answers on for new installs; the 8-bit Kokoro was slower on that CPU and is not used; a 12-word sentence takes about 0.5 s and a 25-word one about 1.75 s once loaded, and a cold first sentence 1.1 s, so no keep-loaded setting is added (Speaches unloads an idle model after 300 s); answers are MP3 (WAV was only 4 % faster to make); Speaches answers an uninstalled voice model with the same "not installed locally" 404 as transcription, and a voice that does not belong to the model with a 422 whose body lists the voices, which Core never logs. Core logs the voice model and voice names (never the text, the address or any credential) when the engine refuses them, and checks the speech container's health before each sentence. Interrupting by speaking ships switched off on every platform (tap only) until the on-device checks are recorded.
- 2026-12-27: Amended after the first try on a real iPhone. No tone plays while Lumogis thinks (it sounded wrong). The first piece of an answer is cut at a comma or a word break, at most 40 characters, because the first sound came 7 to 11 s after the question; the rest is spoken by sentence as decided
- 2026-12-27: On iPhone and iPad the microphone is closed while Lumogis thinks and speaks and opened again to listen, against a crackle on iOS 27.0 and 27.0.1 while an echo-cancelled microphone is open (WebKit bug 326286; one report says 27.2 has it fixed). Not yet confirmed on an affected iPhone. The audio session is set to playback meanwhile, or the silent switch would mute the voice
- 2026-12-27: Amended after the second try at home, where the voice stopped after a couple of words with every question: the second piece took longer to make than the first took to play. With the household voice the pieces now start short and grow only as fast as the sound already waiting allows, and sound is made further ahead (one request at a time, at most three pieces beyond the one playing). Opening Talk also wakes the speech engine with half a second of silence and one word, both dropped, because loading the models after 5 idle minutes made one answer take 12 s and another 19 s. In the same try the crackle did not come back on the affected iPhone (iOS 27.0.1), so the microphone stays closed while Lumogis thinks and speaks
