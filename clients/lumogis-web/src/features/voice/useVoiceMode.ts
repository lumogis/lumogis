// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — the React side of voice mode: builds the real microphone, speech and playback
// for one `VoiceLoop` per open, and exposes its snapshot. The loop calls `send`,
// `stopAnswer` and `homeVoice` through a ref refreshed on every render, so a toggle of the
// chat's web search between two spoken turns is honoured (no stale closure).

import { useCallback, useEffect, useMemo, useRef, useSyncExternalStore } from "react";

import type { ApiClient } from "@/api/client";
import { speakText, transcribeVoice } from "@/api/voice";
import { setVoiceModeStop, stopReadAloud } from "@/features/chat/useReadAloud";

import { createBrowserAudio, voiceModeSupported } from "./browserCapture";
import { createSpeechQueue } from "./speechQueue";
import { VoiceLoop, type VoiceSnapshot, type VoiceTurnSink } from "./voiceLoop";
import { bargeInMode, releaseMicMode } from "./voicePlatform";
import { encodeWav16k, WAV_RATE } from "./wav";

export type VoiceSendFn = (
  text: string,
  sink: VoiceTurnSink,
  opts: { afterStop: boolean },
) => Promise<void>;

export interface VoiceModeArgs {
  client: ApiClient;
  send: VoiceSendFn;
  /** The chat page's own Stop (`cancelStream`). */
  stopAnswer: () => void;
  /** The household's voice is installed (`home_voice_available` from the shell). */
  homeVoice: boolean;
}

export interface VoiceModeHandle {
  /** A secure page with a microphone and an audio worklet. */
  supported: boolean;
  /** Must run inside the tap handler: the audio context unlocks there. */
  open(): void;
  close(): void;
  interrupt(): void;
  tryAgain(): void;
  isOpen: boolean;
  snapshot: VoiceSnapshot;
}

const OFF: VoiceSnapshot = {
  state: "off",
  level: 0,
  transcript: "",
  answerText: "",
  error: null,
  notice: null,
  fatal: false,
  heard: false,
  mode: "text",
  bargeIn: "tap",
  micReady: true,
  debug: { droppedFrames: 0 },
};

/**
 * The speech engine drops its models after 5 idle minutes, and loading them held one answer up
 * for 19 s. Asked while the member is still talking, a real question finds them loading or
 * loaded. Nothing comes of the replies, and a failure shows up with the real request.
 */
function wakeSpeechEngine(client: ApiClient, homeVoice: boolean, signal: AbortSignal): void {
  const silence = encodeWav16k(new Float32Array(WAV_RATE / 2), WAV_RATE);
  void transcribeVoice(client, silence, { signal }).catch(() => undefined);
  if (homeVoice) void speakText(client, "Hello.", signal).catch(() => undefined);
}

function createStore() {
  let loop: VoiceLoop | null = null;
  let unsub: (() => void) | null = null;
  const subs = new Set<() => void>();
  const notify = (): void => subs.forEach((f) => f());
  return {
    set(next: VoiceLoop | null): void {
      unsub?.();
      loop = next;
      unsub = next ? next.subscribe(notify) : null;
      notify();
    },
    get: (): VoiceLoop | null => loop,
    subscribe(cb: () => void): () => void {
      subs.add(cb);
      return () => subs.delete(cb);
    },
    snapshot: (): VoiceSnapshot => (loop ? loop.getSnapshot() : OFF),
  };
}

export function useVoiceMode(args: VoiceModeArgs): VoiceModeHandle {
  const argsRef = useRef(args);
  argsRef.current = args;
  const store = useMemo(createStore, []);
  const snapshot = useSyncExternalStore(store.subscribe, store.snapshot, () => OFF);
  const supported = voiceModeSupported();
  const wakeRef = useRef<AbortController | null>(null);

  const close = useCallback((): void => {
    wakeRef.current?.abort();
    store.get()?.close();
    setVoiceModeStop(null);
    store.set(null);
  }, [store]);

  const open = useCallback((): void => {
    if (!voiceModeSupported() || store.get() !== null) return;
    stopReadAloud(); // one player per page
    const audio = createBrowserAudio({ releaseMic: releaseMicMode() });
    const a = argsRef.current;
    const queue = createSpeechQueue({
      initialMode: a.homeVoice ? "home" : audio.deviceSpeak !== undefined ? "device" : "text",
      speak: (text, signal) => speakText(argsRef.current.client, text, signal),
      decode: audio.decode,
      play: audio.play,
      clock: audio.clock,
      deviceSpeak: audio.deviceSpeak,
    });
    const loop = new VoiceLoop({
      capture: audio.capture,
      transcribe: async (wav, signal) =>
        (await transcribeVoice(argsRef.current.client, wav, { signal })).text,
      send: (text, sink, o) => argsRef.current.send(text, sink, o),
      stopAnswer: () => argsRef.current.stopAnswer(),
      queue,
      bargeIn: bargeInMode(),
    });
    store.set(loop);
    setVoiceModeStop(close);
    void loop.open();
    wakeRef.current = new AbortController();
    wakeSpeechEngine(a.client, a.homeVoice, wakeRef.current.signal);
  }, [close, store]);

  // A hidden page (a locked phone, another tab) ends voice mode: the browser would pause the
  // microphone anyway.
  useEffect(() => {
    const onHide = (): void => {
      if (document.visibilityState === "hidden") close();
    };
    document.addEventListener("visibilitychange", onHide);
    return () => {
      document.removeEventListener("visibilitychange", onHide);
      close();
    };
  }, [close]);

  return {
    supported,
    open,
    close,
    interrupt: () => store.get()?.interrupt(),
    tryAgain: () => store.get()?.tryAgain(),
    isOpen: snapshot.state !== "off",
    snapshot,
  };
}
