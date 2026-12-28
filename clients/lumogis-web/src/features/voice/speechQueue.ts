// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — speaks sentences in order: the household's voice (fetched ahead of the one
// playing, buffers scheduled back to back), else the on-device voice, else text only.
//
// The queue watches how the home voice fails: a code that says "no home voice" switches
// it at once, and two skipped sentences in a row (whatever the code) switch it too, so a
// broken engine never leaves "Speaking…" with no sound. The switch lasts the session.

export type QueueMode = "home" | "device" | "text";

export interface PlayOptions {
  /** Start time on the audio clock; the queue passes the previous buffer's end. */
  when: number;
  onStart(): void;
}

export interface SpeechQueueDeps {
  speak(text: string, signal: AbortSignal): Promise<ArrayBuffer>;
  decode(buf: ArrayBuffer): Promise<AudioBuffer>;
  /** Resolves when the buffer has been played to its end; aborting stops it. */
  play(buf: AudioBuffer, signal: AbortSignal, opts: PlayOptions): Promise<void>;
  /** The audio clock (`AudioContext.currentTime`). */
  clock(): number;
  deviceSpeak?(text: string, signal: AbortSignal, onStart: () => void): Promise<void>;
  initialMode: QueueMode;
}

export interface SpeechQueue {
  enqueue(text: string): void;
  /** No more text will come in this turn. */
  end(): void;
  cancel(): void;
  onIdle(cb: () => void): void;
  /** Fires when the first sound of the turn starts, in both `home` and `device` mode. */
  onPlaying(cb: () => void): void;
  readonly mode: QueueMode;
}

/** The piece playing and at most three after it: what an interrupt can throw away. */
const MAX_ACTIVE = 4;

/** Codes that mean there is no home voice right now. */
const NO_HOME_VOICE = new Set(["tts_disabled", "tts_model_missing", "tts_unreachable"]);

type Outcome =
  | { kind: "audio"; buf: AudioBuffer }
  | { kind: "fallback" }
  | { kind: "skip" }
  | { kind: "aborted" };

interface Item {
  text: string;
  /** A decoded buffer was handed to `play`: it is sounding or about to, so a mode switch keeps it. */
  scheduled: boolean;
  ctrl: AbortController;
  ready: Promise<Outcome> | null;
  /** Its request is out: Core makes one piece at a time, and more would slow each other. */
  fetching: boolean;
  done: boolean;
}

function errorCode(err: unknown): string | undefined {
  const c = (err as { code?: unknown } | null)?.code;
  return typeof c === "string" ? c : undefined;
}

export function createSpeechQueue(deps: SpeechQueueDeps): SpeechQueue {
  let mode: QueueMode = deps.initialMode;
  let gen = 0;
  let items: Item[] = [];
  let ended = false;
  let consuming = false;
  let playingFired = false;
  let idleFired = false;
  let prevEnd = 0;
  let sounding: Promise<void> = Promise.resolve(); // the last scheduled buffer, until it ended
  let skips = 0;
  let waiter: (() => void) | null = null;
  let idleCb: (() => void) | null = null;
  let playingCb: (() => void) | null = null;

  const fireIdleIfDone = (): void => {
    if (!ended || idleFired || consuming) return;
    if (items.some((i) => !i.done)) return;
    idleFired = true;
    idleCb?.();
  };

  const firePlaying = (): void => {
    if (playingFired) return;
    playingFired = true;
    playingCb?.();
  };

  const classify = (err: unknown): "fallback" | "retry" | "skip" => {
    const code = errorCode(err);
    if (code !== undefined && NO_HOME_VOICE.has(code)) return "fallback";
    if (code === "tts_busy" || code === undefined) return "retry"; // busy, or a network error
    return "skip";
  };

  const fetchItem = async (item: Item): Promise<Outcome> => {
    const signal = item.ctrl.signal;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      let raw: ArrayBuffer;
      try {
        raw = await deps.speak(item.text, signal);
      } catch (err) {
        if (signal.aborted) return { kind: "aborted" };
        const how = classify(err);
        if (how === "fallback") return { kind: "fallback" };
        if (how === "skip" || attempt === 1) return { kind: "skip" };
        continue; // busy or a network error: once more
      }
      if (signal.aborted) return { kind: "aborted" };
      try {
        return { kind: "audio", buf: await deps.decode(raw) };
      } catch {
        return signal.aborted ? { kind: "aborted" } : { kind: "skip" };
      }
    }
    return { kind: "skip" };
  };

  /** Start the next fetch, if none is out and fewer than `MAX_ACTIVE` items are unplayed. */
  const pump = (): void => {
    if (mode !== "home" || items.some((i) => i.fetching)) return;
    if (items.filter((i) => i.ready !== null && !i.done).length >= MAX_ACTIVE) return;
    const item = items.find((i) => i.ready === null && !i.done);
    if (item === undefined) return;
    const myGen = gen;
    item.fetching = true;
    item.ready = fetchItem(item).then((out) => {
      item.fetching = false;
      // An aborted or earlier turn's fetch starts nothing.
      if (!item.ctrl.signal.aborted && myGen === gen) pump();
      return out;
    });
  };

  const switchMode = (): void => {
    mode = deps.deviceSpeak ? "device" : "text";
    for (const i of items) {
      if (i.ready === null || i.done || i.scheduled) continue;
      i.ctrl.abort();
      i.ctrl = new AbortController(); // the device voice speaks it next, and `cancel` must reach that
    }
  };

  const runDevice = async (item: Item, myGen: number): Promise<void> => {
    if (mode === "text" || !deps.deviceSpeak) return;
    await sounding; // the household voice finishes what it has begun
    if (myGen !== gen) return;
    try {
      await deps.deviceSpeak(item.text, item.ctrl.signal, firePlayingFor(myGen));
    } catch {
      // A failing on-device voice skips the sentence; the next one may work.
    }
  };

  const firePlayingFor = (myGen: number) => (): void => {
    if (myGen === gen) firePlaying();
  };

  const consume = async (myGen: number): Promise<void> => {
    consuming = true;
    try {
      for (let i = 0; myGen === gen; i += 1) {
        while (myGen === gen && i >= items.length && !ended) {
          await new Promise<void>((r) => {
            waiter = r;
          });
        }
        if (myGen !== gen) return;
        const item = items[i];
        if (item === undefined) break; // ended, nothing more
        pump();
        // The window is full: wait for a slot instead of fetching an item `pump` refused to
        // start.
        while (mode === "home" && item.ready === null && myGen === gen) {
          await new Promise<void>((r) => {
            waiter = r;
          });
          pump();
        }
        if (myGen !== gen) return;
        if (mode === "home") {
          const out = await (item.ready ?? fetchItem(item));
          if (myGen !== gen) return;
          if (out.kind === "audio") {
            skips = 0;
            const when = Math.max(prevEnd, deps.clock());
            prevEnd = when + out.buf.duration;
            const target = item;
            target.scheduled = true;
            sounding = deps
              .play(out.buf, target.ctrl.signal, { when, onStart: firePlayingFor(myGen) })
              .catch(() => undefined)
              .then(() => {
                target.done = true;
                if (myGen !== gen) return;
                pump();
                wake(); // a slot opened: the consumer may be waiting for it
                fireIdleIfDone();
              });
            continue;
          }
          if (out.kind === "aborted") {
            item.done = true;
            continue;
          }
          if (out.kind === "fallback") {
            switchMode();
            await runDevice(item, myGen);
          } else {
            skips += 1;
            if (skips >= 2) {
              switchMode();
              await runDevice(item, myGen);
            }
          }
        } else {
          await runDevice(item, myGen);
        }
        item.done = true;
        pump();
      }
    } finally {
      if (myGen === gen) {
        consuming = false;
        fireIdleIfDone();
      }
    }
  };

  const resetTurn = (): void => {
    gen += 1;
    items = [];
    ended = false;
    consuming = false;
    playingFired = false;
    idleFired = false;
    prevEnd = 0;
    skips = 0;
    wake();
  };

  const wake = (): void => {
    const w = waiter;
    waiter = null;
    w?.();
  };

  return {
    enqueue(text) {
      if (idleFired) resetTurn(); // the previous turn finished: this is the next one
      items.push({ text, ctrl: new AbortController(), scheduled: false, ready: null, fetching: false, done: false });
      pump();
      if (!consuming) void consume(gen);
      wake();
    },
    end() {
      if (idleFired) resetTurn(); // the previous turn finished and nothing new came: do not replay it
      ended = true;
      if (!consuming && items.length > 0) void consume(gen);
      wake();
      fireIdleIfDone();
    },
    cancel() {
      for (const i of items) i.ctrl.abort();
      resetTurn();
    },
    onIdle(cb) {
      idleCb = cb;
    },
    onPlaying(cb) {
      playingCb = cb;
    },
    get mode() {
      return mode;
    },
  };
}
