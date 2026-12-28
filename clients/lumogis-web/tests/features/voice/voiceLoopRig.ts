// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// A VoiceLoop wired to fakes, driven by synthetic frames on a fake clock (vi fake timers).
import { vi } from "vitest";

import { ApiError } from "@/api/client";
import type { SpeechQueue } from "@/features/voice/speechQueue";
import {
  VoiceLoop,
  type VoiceCapture,
  type VoiceTurnSink,
} from "@/features/voice/voiceLoop";
import type { BargeIn } from "@/features/voice/voicePlatform";

import { FRAME, LOUD, QUIET, RATE } from "./frames";

export { ApiError, LOUD, QUIET };

export interface Rig {
  loop: VoiceLoop;
  frames(rms: number, ms: number): void;
  /** Audio the page never got: the next frame's `currentFrame` jumps. */
  gap(): void;
  /** One utterance: quiet (to learn the floor, first time only), loud, quiet to the end. */
  say(loudMs?: number): void;
  sends: { text: string; sink: VoiceTurnSink; afterStop: boolean }[];
  transcribes: { signal: AbortSignal; resolve(text: string): void; reject(e: unknown): void }[];
  queueLog: string[];
  queue: SpeechQueue & { idle(): void; playing(): void };
  stopAnswer: ReturnType<typeof vi.fn>;
  capture: VoiceCapture & {
    tracks: boolean[];
    closed: number;
    end(): void;
    mic(live: boolean): void;
    /** The handlers of every session opened, oldest first. */
    opened: Parameters<VoiceCapture["open"]>[0][];
    reject(e: unknown): void;
  };
  open(): Promise<void>;
  flush(): Promise<void>;
}

export function makeRig(
  opts: { bargeIn?: BargeIn; openFails?: unknown; releasesMic?: boolean } = {},
): Rig {
  let handlers: Parameters<VoiceCapture["open"]>[0] | null = null;
  let seq = 0;
  const capture: Rig["capture"] = {
    tracks: [],
    closed: 0,
    releasesMic: opts.releasesMic ?? false,
    opened: [],
    mic(live) {
      handlers?.onMic(live);
    },
    open: async (h) => {
      handlers = h;
      capture.opened.push(h);
      if (opts.openFails !== undefined) throw opts.openFails;
    },
    setTrackEnabled(e) {
      capture.tracks.push(e);
    },
    close() {
      capture.closed += 1;
    },
    end() {
      handlers?.onEnded();
    },
    reject() {},
  };
  const queueLog: string[] = [];
  let idleCb: () => void = () => undefined;
  let playingCb: () => void = () => undefined;
  const queue: Rig["queue"] = {
    enqueue: (t) => void queueLog.push(`enqueue:${t}`),
    end: () => void queueLog.push("end"),
    cancel: () => void queueLog.push("cancel"),
    onIdle: (cb) => void (idleCb = cb),
    onPlaying: (cb) => void (playingCb = cb),
    mode: "home",
    idle: () => idleCb(),
    playing: () => playingCb(),
  };
  const transcribes: Rig["transcribes"] = [];
  const sends: Rig["sends"] = [];
  const stopAnswer = vi.fn();
  const loop = new VoiceLoop({
    capture,
    transcribe: (_wav, signal) =>
      new Promise<string>((resolve, reject) => {
        transcribes.push({ signal, resolve, reject });
      }),
    send: async (text, sink, o) => {
      sends.push({ text, sink, afterStop: o.afterStop });
    },
    stopAnswer,
    queue,
    bargeIn: opts.bargeIn ?? "tap",
  });
  let learned = false;
  const frames = (rms: number, ms: number): void => {
    for (let t = 0; t < ms; t += 20) {
      seq += FRAME;
      handlers?.onFrame({ rms, samples: new Float32Array(FRAME).fill(rms), sampleRate: RATE, currentFrame: seq });
      vi.advanceTimersByTime(20);
    }
  };
  return {
    loop,
    frames,
    gap() {
      seq += FRAME * 10;
    },
    say(loudMs = 800) {
      if (!learned) {
        frames(QUIET, 1000);
        learned = true;
      }
      frames(LOUD, loudMs);
      frames(QUIET, 1000);
    },
    sends,
    transcribes,
    queueLog,
    queue,
    stopAnswer,
    capture,
    open: () => loop.open(),
    flush: async () => {
      for (let i = 0; i < 5; i += 1) await Promise.resolve();
    },
  };
}
