// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — turn detection for voice mode: an energy end-pointer on 20 ms frames.
//
// NOTE: if a kitchen with a fan defeats this (Pass 0 P0-6 / Chunk P-4), the upgrade is a
// Silero VAD (V2). That needs `'wasm-unsafe-eval'` in the CSP `script-src`, a change Thomas
// approves before any code.
//
// Time is AUDIO time: the clock is the sum of `samples.length / sampleRate` over the frames
// given, never the wall clock. Frames posted by the worklet reach a busy main thread in
// bursts (streamed Markdown, decoding); a message-arrival clock would see twenty frames as
// one instant.

export const START_MS = 200;
export const START_RATIO = 3.0;
export const END_MS = 900;
export const END_RATIO = 2.0;
export const PREROLL_MS = 300;
export const MAX_UTTERANCE_MS = 60_000;
export const MIN_UTTERANCE_MS = 350;
export const BARGE_RATIO = 5.0;
export const BARGE_MS = 300;
export const FLOOR_MIN = 1e-4;
/** Slow EMA per frame; faster while the first 200 ms teach the floor. */
const FLOOR_ALPHA = 0.02;
const FLOOR_WARMUP_ALPHA = 0.2;
const FLOOR_WARMUP_MS = 200;

export type EndpointerMode = "listening" | "speaking" | "paused";

export interface EndpointFrame {
  rms: number;
  samples: Float32Array;
  sampleRate: number;
}

export type EndpointEvent =
  | { type: "speech-start" }
  | { type: "barge-in" }
  /**
   * An utterance shorter than `MIN_UTTERANCE_MS` ended: nothing to send. The loop clears its
   * "heard you" ring and its barge-in mark on it (a cough that passed `BARGE_MS` but not the
   * minimum would otherwise leave both set for the next question).
   */
  | { type: "speech-dropped" }
  | {
      type: "speech-end";
      samples: Float32Array;
      sampleRate: number;
      reason: "silence" | "max";
      /** Time of frames above `floor × START_RATIO`: the loop's transcript guard reads it. */
      voicedMs: number;
    };

export interface Endpointer {
  push(frame: EndpointFrame): EndpointEvent | null;
  setMode(mode: EndpointerMode): void;
  reset(): void;
}

interface Stored {
  samples: Float32Array;
  ms: number;
}

export function createEndpointer(): Endpointer {
  let mode: EndpointerMode = "listening";
  let clockMs = 0;
  let floor: number | null = null;
  let sampleRate = 48000;
  // Frames kept before an utterance starts: the pre-roll plus the current loud run.
  let recent: Stored[] = [];
  let recentMs = 0;
  let runMs = 0; // consecutive time above the start (or barge) threshold
  // The utterance in progress (null while waiting).
  let utt: Stored[] | null = null;
  let uttMs = 0;
  let voicedMs = 0;
  let quietMs = 0;

  const dropUtterance = (): void => {
    utt = null;
    uttMs = 0;
    voicedMs = 0;
    quietMs = 0;
    recent = [];
    recentMs = 0;
    runMs = 0;
  };

  const trimRecent = (): void => {
    while (recent.length > 1 && recentMs - (recent[0]?.ms ?? 0) >= PREROLL_MS + runMs) {
      recentMs -= recent[0]?.ms ?? 0;
      recent.shift();
    }
  };

  const beginUtterance = (): void => {
    utt = recent;
    uttMs = runMs;
    voicedMs = runMs;
    quietMs = 0;
    recent = [];
    recentMs = 0;
  };

  const concat = (parts: Stored[]): Float32Array => {
    let n = 0;
    for (const p of parts) n += p.samples.length;
    const out = new Float32Array(n);
    let off = 0;
    for (const p of parts) {
      out.set(p.samples, off);
      off += p.samples.length;
    }
    return out;
  };

  const finish = (reason: "silence" | "max"): EndpointEvent => {
    const parts = utt ?? [];
    const speechMs = uttMs - quietMs;
    const ev: EndpointEvent | null =
      speechMs >= MIN_UTTERANCE_MS
        ? { type: "speech-end", samples: concat(parts), sampleRate, reason, voicedMs }
        : { type: "speech-dropped" };
    // The floor was frozen in the utterance; the detector goes back to waiting.
    utt = null;
    uttMs = 0;
    voicedMs = 0;
    quietMs = 0;
    recent = [];
    recentMs = 0;
    runMs = 0;
    return ev;
  };

  const push = (frame: EndpointFrame): EndpointEvent | null => {
    if (mode === "paused" || frame.samples.length === 0) return null;
    const ms = (frame.samples.length / frame.sampleRate) * 1000;
    clockMs += ms;
    sampleRate = frame.sampleRate;
    if (floor === null) floor = Math.max(frame.rms, FLOOR_MIN);
    const f = floor;
    const stored: Stored = { samples: frame.samples, ms };

    if (utt !== null) {
      // In an utterance the floor is frozen: speech must not raise it.
      utt.push(stored);
      uttMs += ms;
      if (frame.rms >= f * START_RATIO) voicedMs += ms;
      if (frame.rms < f * END_RATIO) quietMs += ms;
      else quietMs = 0;
      if (uttMs >= MAX_UTTERANCE_MS) return finish("max");
      if (quietMs >= END_MS) return finish("silence");
      return null;
    }

    const ratio = mode === "speaking" ? BARGE_RATIO : START_RATIO;
    const need = mode === "speaking" ? BARGE_MS : START_MS;
    const loud = frame.rms >= f * ratio;
    recent.push(stored);
    recentMs += ms;
    if (loud) runMs += ms;
    else runMs = 0;
    trimRecent();
    // The floor follows quiet frames of the listening modes only: never speech, never
    // playback residue in "speaking".
    if (mode === "listening" && !loud) {
      const a = clockMs <= FLOOR_WARMUP_MS ? FLOOR_WARMUP_ALPHA : FLOOR_ALPHA;
      floor = Math.max(FLOOR_MIN, f * (1 - a) + frame.rms * a);
    }
    if (runMs >= need) {
      beginUtterance();
      if (mode === "speaking") {
        // Hand-over: the utterance goes on in "listening", with the speech already heard.
        mode = "listening";
        return { type: "barge-in" };
      }
      return { type: "speech-start" };
    }
    return null;
  };

  return {
    push,
    setMode(next) {
      if (next === mode) return;
      mode = next;
      dropUtterance();
    },
    reset() {
      dropUtterance();
      floor = null;
      clockMs = 0;
      mode = "listening";
    },
  };
}
