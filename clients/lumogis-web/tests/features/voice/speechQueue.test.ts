// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { describe, expect, it, vi } from "vitest";

import { createSpeechQueue, type QueueMode, type SpeechQueueDeps } from "@/features/voice/speechQueue";

const tick = (): Promise<void> => new Promise((r) => setTimeout(r, 0));

class Code extends Error {
  constructor(readonly code: string | undefined) {
    super(code ?? "network");
  }
}

interface Pending {
  text: string;
  signal: AbortSignal;
  resolve(): void;
  reject(e: unknown): void;
}

function rig(opts: { initialMode?: QueueMode; device?: boolean } = {}) {
  const speaks: Pending[] = [];
  const plays: { buf: AudioBuffer; when: number; signal: AbortSignal; finish(): void; start(): void }[] = [];
  const device: { text: string; signal: AbortSignal; abortedAtStart: boolean }[] = [];
  const deps: SpeechQueueDeps = {
    initialMode: opts.initialMode ?? "home",
    clock: () => 0,
    speak: (text, signal) =>
      new Promise<ArrayBuffer>((resolve, reject) => {
        speaks.push({ text, signal, resolve: () => resolve(new ArrayBuffer(1)), reject });
      }),
    decode: async () => ({ duration: 1 }) as AudioBuffer,
    play: (buf, signal, o) =>
      new Promise<void>((resolve) => {
        plays.push({ buf, when: o.when, signal, finish: resolve, start: o.onStart });
        signal.addEventListener("abort", () => resolve());
      }),
    ...(opts.device
      ? {
          deviceSpeak: async (text: string, signal: AbortSignal, onStart: () => void) => {
            device.push({ text, signal, abortedAtStart: signal.aborted });
            onStart();
          },
        }
      : {}),
  };
  const q = createSpeechQueue(deps);
  const idle = vi.fn();
  const playing = vi.fn();
  q.onIdle(idle);
  q.onPlaying(playing);
  return { q, speaks, plays, device, idle, playing };
}

describe("speechQueue", () => {
  const FIVE = ["one one one one", "two two two two", "three three three", "four four four", "five five five five"];

  it("has one fetch out at a time, and fetches on while the first piece still plays", async () => {
    const r = rig();
    for (const t of FIVE) r.q.enqueue(t);
    await tick();
    expect(r.speaks.map((s) => s.text)).toEqual(FIVE.slice(0, 1));
    r.speaks[0]!.resolve();
    await tick();
    expect(r.plays).toHaveLength(1);
    expect(r.speaks.map((s) => s.text)).toEqual(FIVE.slice(0, 2));
    r.speaks[1]!.resolve();
    await tick();
    expect(r.speaks.map((s) => s.text)).toEqual(FIVE.slice(0, 3));
  });

  it("never holds more than four unplayed pieces, and fetches the next when one ends", async () => {
    const r = rig();
    for (const t of FIVE) r.q.enqueue(t);
    await tick();
    for (let i = 0; i < 4; i += 1) {
      r.speaks[i]!.resolve();
      await tick();
    }
    expect(r.plays).toHaveLength(4);
    expect(r.speaks).toHaveLength(4);
    r.plays[0]!.finish();
    await tick();
    expect(r.speaks.map((s) => s.text)).toEqual(FIVE);
  });

  it("a fetch of a cancelled turn that returns late starts nothing", async () => {
    const r = rig();
    for (const t of FIVE) r.q.enqueue(t);
    await tick();
    r.q.cancel();
    expect(r.speaks[0]!.signal.aborted).toBe(true);
    r.speaks[0]!.resolve();
    await tick();
    expect(r.speaks).toHaveLength(1);
    r.q.enqueue("six six six six");
    r.q.enqueue("seven seven seven");
    await tick();
    expect(r.speaks.map((s) => s.text)).toEqual(["one one one one", "six six six six"]);
  });

  it("a fetch that fails lets the next one start", async () => {
    const r = rig();
    for (const t of FIVE.slice(0, 2)) r.q.enqueue(t);
    await tick();
    r.speaks[0]!.reject(new Code("tts_processing_error"));
    await tick();
    expect(r.speaks.map((s) => s.text)).toEqual(FIVE.slice(0, 2));
  });

  it("a turn that ends with nothing to say does not replay the one before", async () => {
    const r = rig();
    r.q.enqueue("one one one one");
    r.q.end();
    await tick();
    r.speaks[0]!.resolve();
    await tick();
    r.plays[0]?.finish();
    await tick();
    expect(r.idle).toHaveBeenCalledTimes(1);
    r.q.end(); // the next turn: an error, no sentence
    await tick();
    expect(r.plays).toHaveLength(1);
    expect(r.idle).toHaveBeenCalledTimes(2);
  });

  it("schedules buffers back to back on the audio clock, not on 'ended'", async () => {
    const r = rig();
    r.q.enqueue("one one one one");
    r.q.enqueue("two two two two");
    await tick();
    r.speaks[0]!.resolve();
    await tick();
    r.speaks[1]!.resolve();
    await tick();
    expect(r.plays.map((p) => p.when)).toEqual([0, 1]); // the second starts where the first ends
  });

  it("cancel() aborts the fetch that is out and the playing source", async () => {
    const r = rig();
    r.q.enqueue("one one one one");
    r.q.enqueue("two two two two");
    await tick();
    r.speaks[0]!.resolve();
    await tick();
    r.q.cancel();
    expect(r.speaks).toHaveLength(2); // the second is still out
    expect(r.speaks.every((s) => s.signal.aborted)).toBe(true);
    expect(r.plays[0]?.signal.aborted).toBe(true);
    expect(r.idle).not.toHaveBeenCalled();
  });

  it("switches to the on-device voice when the home voice is missing, and re-speaks the sentence", async () => {
    const r = rig({ device: true });
    r.q.enqueue("one one one one");
    await tick();
    r.speaks[0]!.reject(new Code("tts_model_missing"));
    await tick();
    expect(r.q.mode).toBe("device");
    expect(r.device.map((d) => d.text)).toEqual(["one one one one"]);
    r.q.enqueue("two two two two");
    await tick();
    expect(r.device).toHaveLength(2);
    expect(r.speaks).toHaveLength(1); // nothing more asks the home voice
  });

  it("a switch to the on-device voice loses no sentence, and cancel() still reaches it", async () => {
    const r = rig({ device: true });
    r.q.enqueue("one one one one");
    r.q.enqueue("two two two two");
    await tick();
    r.speaks[0]!.reject(new Code("tts_unreachable"));
    await tick();
    // The real voice says nothing for a signal that is aborted already.
    expect(r.device.map((d) => [d.text, d.abortedAtStart])).toEqual([
      ["one one one one", false],
      ["two two two two", false],
    ]);
    r.q.cancel();
    expect(r.device.every((d) => d.signal.aborted)).toBe(true);
  });

  it("the on-device voice waits until the household voice has finished what it began", async () => {
    const r = rig({ device: true });
    r.q.enqueue("one one one one");
    r.q.enqueue("two two two two");
    await tick();
    r.speaks[0]!.resolve();
    await tick();
    r.speaks[1]!.reject(new Code("tts_unreachable"));
    await tick();
    expect(r.q.mode).toBe("device");
    expect(r.plays[0]!.signal.aborted).toBe(false); // sentence one plays to its end
    expect(r.device).toHaveLength(0); // no two voices at once
    r.plays[0]!.finish();
    await tick();
    expect(r.device.map((d) => d.text)).toEqual(["two two two two"]);
  });

  it("cancel() while the on-device voice waits: it says nothing", async () => {
    const r = rig({ device: true });
    r.q.enqueue("one one one one");
    r.q.enqueue("two two two two");
    await tick();
    r.speaks[0]!.resolve();
    await tick();
    r.speaks[1]!.reject(new Code("tts_unreachable"));
    await tick();
    r.q.cancel();
    await tick();
    expect(r.device).toHaveLength(0);
  });

  it("falls to text mode without a device voice: nothing is played", async () => {
    const r = rig();
    r.q.enqueue("one one one one");
    await tick();
    r.speaks[0]!.reject(new Code("tts_disabled"));
    await tick();
    expect(r.q.mode).toBe("text");
    r.q.end();
    await tick();
    expect(r.plays).toHaveLength(0);
    expect(r.playing).not.toHaveBeenCalled();
    expect(r.idle).toHaveBeenCalledTimes(1);
  });

  it("retries a busy sentence once, then skips it", async () => {
    const r = rig();
    r.q.enqueue("one one one one");
    await tick();
    r.speaks[0]!.reject(new Code("tts_busy"));
    await tick();
    expect(r.speaks).toHaveLength(2); // the one retry
    r.speaks[1]!.reject(new Code("tts_busy"));
    r.q.end();
    await tick();
    expect(r.plays).toHaveLength(0);
    expect(r.idle).toHaveBeenCalledTimes(1);
  });

  it("fires idle only after end() and the last sound", async () => {
    const r = rig();
    r.q.enqueue("one one one one");
    await tick();
    r.speaks[0]!.resolve();
    await tick();
    expect(r.idle).not.toHaveBeenCalled();
    r.q.end();
    expect(r.idle).not.toHaveBeenCalled(); // still playing
    r.plays[0]?.finish();
    await tick();
    expect(r.idle).toHaveBeenCalledTimes(1);
  });

  it("two skipped sentences in a row switch to the device voice; one failure then a success does not", async () => {
    const a = rig({ device: true });
    a.q.enqueue("one one one one");
    a.q.enqueue("two two two two");
    await tick();
    a.speaks[0]!.reject(new Code("tts_processing_error"));
    await tick();
    a.speaks[1]!.reject(new Code("tts_processing_error"));
    await tick();
    expect(a.q.mode).toBe("device");
    a.q.enqueue("three three three");
    await tick();
    expect(a.device.map((d) => d.text)).toEqual(["two two two two", "three three three"]);

    const b = rig({ device: true });
    b.q.enqueue("one one one one");
    b.q.enqueue("two two two two");
    await tick();
    b.speaks[0]!.reject(new Code("tts_processing_error"));
    await tick();
    b.speaks[1]!.resolve();
    await tick();
    expect(b.q.mode).toBe("home");
  });

  it("fires onPlaying once per turn, in home mode and in device mode", async () => {
    const home = rig();
    home.q.enqueue("one one one one");
    home.q.enqueue("two two two two");
    await tick();
    home.speaks[0]!.resolve();
    await tick();
    home.speaks[1]!.resolve();
    await tick();
    home.plays[0]?.start();
    home.plays[1]?.start();
    expect(home.playing).toHaveBeenCalledTimes(1);

    const dev = rig({ initialMode: "device", device: true });
    dev.q.enqueue("one one one one");
    dev.q.enqueue("two two two two");
    await tick();
    expect(dev.playing).toHaveBeenCalledTimes(1);
  });

  it("starts the next turn clean after one finished", async () => {
    const r = rig();
    r.q.enqueue("one one one one");
    r.q.end();
    await tick();
    r.speaks[0]!.resolve();
    await tick();
    r.plays[0]?.finish();
    await tick();
    expect(r.idle).toHaveBeenCalledTimes(1);
    r.q.enqueue("again again again");
    r.q.end();
    await tick();
    expect(r.speaks).toHaveLength(2);
  });
});
