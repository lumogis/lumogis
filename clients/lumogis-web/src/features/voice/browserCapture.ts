// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — the real microphone, audio context and playback tools of voice mode. ONE
// AudioContext per open: it captures through the worklet and plays the home voice, and it is
// created inside the tap handler (iOS only unlocks audio there).

import { VOICE_UNAVAILABLE } from "@/copy/voice";
import { pickLocalVoice } from "@/features/chat/readAloud";

import type { PlayOptions } from "./speechQueue";
import { VoiceUnavailableError, type VoiceCapture, type VoiceFrame } from "./voiceLoop";
import workletUrl from "./workletUrl";

type AudioContextCtor = typeof AudioContext;

/** The page's `AudioContext` constructor (`webkitAudioContext` on older Safari), if any. */
export function contextConstructor(): AudioContextCtor | undefined {
  if (typeof window === "undefined") return undefined;
  const w = window as unknown as { AudioContext?: AudioContextCtor; webkitAudioContext?: AudioContextCtor };
  return w.AudioContext ?? w.webkitAudioContext;
}

/** Can this page do voice mode at all: a secure page, a microphone, and an audio worklet. */
export function voiceModeSupported(): boolean {
  if (typeof window === "undefined" || !window.isSecureContext) return false;
  if (typeof navigator === "undefined" || typeof navigator.mediaDevices?.getUserMedia !== "function") return false;
  const Ctor = contextConstructor();
  return Ctor !== undefined && typeof AudioWorkletNode !== "undefined";
}

/** Schedule one decoded buffer on `c`'s clock; resolves when it ended or was aborted. */
export function playBuffer(
  c: AudioContext,
  buf: AudioBuffer,
  signal: AbortSignal,
  opts: PlayOptions,
): Promise<void> {
  return new Promise<void>((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const src = c.createBufferSource();
    src.buffer = buf;
    src.connect(c.destination);
    let startTimer: ReturnType<typeof setTimeout> | null = null;
    const done = (): void => {
      if (startTimer !== null) clearTimeout(startTimer);
      signal.removeEventListener("abort", onAbort);
      resolve();
    };
    const onAbort = (): void => {
      try {
        src.stop();
      } catch {
        // not started yet
      }
      done();
    };
    signal.addEventListener("abort", onAbort, { once: true });
    src.onended = done;
    src.start(opts.when);
    startTimer = setTimeout(opts.onStart, Math.max(0, (opts.when - c.currentTime) * 1000));
  });
}

export interface BrowserAudio {
  capture: VoiceCapture;
  decode(buf: ArrayBuffer): Promise<AudioBuffer>;
  play(buf: AudioBuffer, signal: AbortSignal, opts: PlayOptions): Promise<void>;
  clock(): number;
  deviceSpeak: ((text: string, signal: AbortSignal, onStart: () => void) => Promise<void>) | undefined;
}

const RESUME_GRACE_MS = 1000;
const MIC_CONSTRAINTS: MediaStreamConstraints = {
  audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
};

/** `releaseMic`: "off" closes the microphone instead of muting its track (voicePlatform). */
export function createBrowserAudio(opts: { releaseMic: boolean }): BrowserAudio {
  let ctx: AudioContext | null = null;
  let stream: MediaStream | null = null;
  let node: AudioWorkletNode | null = null;
  let source: MediaStreamAudioSourceNode | null = null;
  let sink: GainNode | null = null;
  let wakeLock: { release(): Promise<void> } | null = null;
  let opened = false;
  let hooks: Parameters<VoiceCapture["open"]>[0] | null = null;
  // For a releasing capture: is the microphone wanted on, and which reopening is the latest.
  let wanted = false;
  let micGen = 0;
  let ownsAudioSession = false;

  // Safari only. With no microphone open it treats Web Audio as "ambient", which the iPhone's
  // silent switch mutes; "playback" is not muted.
  const setAudioSession = (type: "playback" | "play-and-record" | "auto"): void => {
    const session = (navigator as Navigator & { audioSession?: { type: string } }).audioSession;
    if (session === undefined) return;
    try {
      session.type = type;
      ownsAudioSession = type !== "auto";
    } catch {
      // not settable here: leave it
    }
  };

  const watchTracks = (s: MediaStream): void => {
    s.getAudioTracks().forEach((t) =>
      t.addEventListener("ended", () => {
        if (opened && s === stream) hooks?.onEnded();
      }),
    );
  };

  const releaseMicrophone = (): void => {
    if (!wanted) return;
    wanted = false;
    micGen += 1;
    source?.disconnect();
    source = null;
    stream?.getTracks().forEach((t) => t.stop());
    stream = null;
    setAudioSession("playback"); // after the stop: "playback" ends a live capture
    hooks?.onMic(false);
  };

  const reopenMicrophone = (): void => {
    const context = ctx;
    const worklet = node;
    if (wanted || context === null || worklet === null) return;
    wanted = true;
    const gen = ++micGen;
    setAudioSession("play-and-record");
    // No timeout: if Safari asks for permission again, the member needs time to answer.
    void navigator.mediaDevices
      .getUserMedia(MIC_CONSTRAINTS)
      .then((granted) => {
        if (gen !== micGen) {
          granted.getTracks().forEach((t) => t.stop());
          return;
        }
        stream = granted;
        source = context.createMediaStreamSource(granted);
        source.connect(worklet);
        watchTracks(granted);
        hooks?.onMic(true);
      })
      .catch(() => {
        if (gen === micGen) hooks?.onEnded();
      });
  };

  const releaseAll = (): void => {
    opened = false;
    wanted = false;
    micGen += 1;
    try {
      node?.port.close();
      node?.disconnect();
      source?.disconnect();
      sink?.disconnect();
    } catch {
      // already gone
    }
    stream?.getTracks().forEach((t) => t.stop());
    void wakeLock?.release().catch(() => undefined);
    wakeLock = null;
    if (ctx !== null) void ctx.close().catch(() => undefined);
    ctx = node = null;
    source = sink = null;
    stream = null;
    // Only if this instance set it: a late refusal must not touch a newer session's.
    if (ownsAudioSession) setAudioSession("auto");
  };

  const capture: VoiceCapture = {
    releasesMic: opts.releaseMic,
    open(handlers) {
      hooks = handlers;
      const Ctor = contextConstructor();
      if (Ctor === undefined) return Promise.reject(new VoiceUnavailableError(VOICE_UNAVAILABLE));
      // Synchronous part: inside the tap handler, so the context unlocks on iOS.
      let context: AudioContext;
      try {
        context = new Ctor();
      } catch {
        return Promise.reject(new VoiceUnavailableError(VOICE_UNAVAILABLE));
      }
      ctx = context;
      void context.resume().catch(() => undefined);
      const mic = navigator.mediaDevices.getUserMedia(MIC_CONSTRAINTS);
      return (async () => {
        let granted: MediaStream;
        try {
          granted = await mic;
        } catch (err) {
          releaseAll();
          throw err;
        }
        if (ctx !== context) {
          // Closed while the permission prompt was open: do not leave the microphone on.
          granted.getTracks().forEach((t) => t.stop());
          return;
        }
        stream = granted;
        try {
          await context.audioWorklet.addModule(workletUrl);
        } catch {
          console.warn("voice mode: the audio worklet did not load");
          releaseAll();
          throw new VoiceUnavailableError(VOICE_UNAVAILABLE);
        }
        if (ctx !== context) return; // closed while the microphone was being granted
        source = context.createMediaStreamSource(stream);
        node = new AudioWorkletNode(context, "lumogis-endpointing");
        node.port.onmessage = (ev: MessageEvent<{ rms: number; samples: Float32Array; currentFrame: number }>) => {
          const d = ev.data;
          const frame: VoiceFrame = {
            rms: d.rms,
            samples: d.samples,
            sampleRate: context.sampleRate,
            currentFrame: d.currentFrame,
          };
          handlers.onFrame(frame);
        };
        // A worklet with no output path may never be pulled: route it into a muted gain.
        sink = context.createGain();
        sink.gain.value = 0;
        source.connect(node);
        node.connect(sink);
        sink.connect(context.destination);
        opened = true;
        wanted = true;

        watchTracks(stream);
        context.onstatechange = () => {
          if (!opened || context.state === "running") return;
          // The browser paused the context: one resume, then give up.
          void context.resume().catch(() => undefined);
          setTimeout(() => {
            if (opened && ctx === context && context.state !== "running") handlers.onEnded();
          }, RESUME_GRACE_MS);
        };
        const nav = navigator as Navigator & {
          wakeLock?: { request(type: "screen"): Promise<{ release(): Promise<void> }> };
        };
        void nav.wakeLock?.request("screen").then(
          (lock) => {
            if (opened) wakeLock = lock;
            else void lock.release().catch(() => undefined);
          },
          () => undefined,
        );
      })();
    },
    setTrackEnabled(enabled) {
      if (opts.releaseMic) {
        if (enabled) reopenMicrophone();
        else releaseMicrophone();
        return;
      }
      stream?.getAudioTracks().forEach((t) => {
        t.enabled = enabled;
      });
    },
    close() {
      releaseAll();
    },
  };

  const decode = (buf: ArrayBuffer): Promise<AudioBuffer> => {
    if (ctx === null) return Promise.reject(new Error("no audio context"));
    return ctx.decodeAudioData(buf);
  };

  const play = (buf: AudioBuffer, signal: AbortSignal, opts: PlayOptions): Promise<void> =>
    ctx === null ? Promise.resolve() : playBuffer(ctx, buf, signal, opts);

  const hasDeviceVoice = (): boolean => {
    const s = typeof window !== "undefined" ? window.speechSynthesis : undefined;
    return s !== undefined && pickLocalVoice(s.getVoices(), navigator.language) !== null;
  };

  const deviceSpeak = (text: string, signal: AbortSignal, onStart: () => void): Promise<void> =>
    new Promise<void>((resolve) => {
      const s = window.speechSynthesis;
      const voice = s === undefined ? null : pickLocalVoice(s.getVoices(), navigator.language);
      if (s === undefined || voice === null || signal.aborted) {
        resolve();
        return;
      }
      const u = new SpeechSynthesisUtterance(text);
      u.voice = voice; // on-device only: `localService` is the browser's own claim
      u.lang = voice.lang;
      u.onstart = onStart;
      const finish = (): void => {
        signal.removeEventListener("abort", onAbort);
        resolve();
      };
      const onAbort = (): void => {
        s.cancel();
        finish();
      };
      signal.addEventListener("abort", onAbort, { once: true });
      u.onend = finish;
      u.onerror = finish;
      s.speak(u);
    });

  return {
    capture,
    decode,
    play,
    clock: () => ctx?.currentTime ?? 0,
    get deviceSpeak() {
      return hasDeviceVoice() ? deviceSpeak : undefined;
    },
  } as BrowserAudio;
}
