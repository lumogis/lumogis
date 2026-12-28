// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Read aloud" with the browser's own on-device voices (LUM-1047). One player per page
// (P10): starting one answer stops the other, and the page stops it on a chat change and on
// unmount. No cloud voice: `utterance.voice` is always a `localService` voice. LUM-1042: a
// device with NO on-device voice uses the household's own voice (`POST /api/v1/voice/speak`)
// when Core has one; with an on-device voice, Read aloud is exactly what it was. With neither,
// the button is not rendered.

import { useCallback, useEffect, useState, useSyncExternalStore } from "react";

import { speakText } from "@/api/voice";
import type { ApiClient } from "@/api/client";
import { notifyError } from "@/copy/feedback";
import { contextConstructor, playBuffer } from "@/features/voice/browserCapture";
import { createSpeechQueue } from "@/features/voice/speechQueue";

import { chunkForSpeech, pickLocalVoice, speechTextFrom } from "./readAloud";

export const READ_ALOUD_FAILED_COPY = "Couldn't read this answer aloud.";

let playingId: string | null = null;
// Bumped by every start/stop, so a late event from a cancelled run cannot change the state.
let run = 0;
const listeners = new Set<() => void>();

function setPlaying(id: string | null): void {
  playingId = id;
  listeners.forEach((l) => l());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function synth(): SpeechSynthesis | undefined {
  return typeof window !== "undefined" ? window.speechSynthesis : undefined;
}

// The household's voice, while it plays (LUM-1042): cancelling it stops the queue and the context.
let homeStop: (() => void) | null = null;
// Voice mode's own close, registered while it is open: one player per page (decision D-G).
let voiceModeStop: (() => void) | null = null;

/** Voice mode registers its `close` here while open, and clears it (null) when it closes. */
export function setVoiceModeStop(fn: (() => void) | null): void {
  voiceModeStop = fn;
}

export function stopReadAloud(): void {
  run += 1;
  synth()?.cancel();
  homeStop?.();
  homeStop = null;
  setPlaying(null);
}

function hasLocalVoice(): boolean {
  const s = synth();
  if (s === undefined) return false;
  return s.getVoices().some((v) => v.localService === true);
}

/** True when the browser lists at least one on-device voice (re-read on `voiceschanged`). */
export function useLocalVoiceAvailable(): boolean {
  const [available, setAvailable] = useState(hasLocalVoice);
  useEffect(() => {
    const s = synth();
    if (s === undefined) {
      setAvailable(false);
      return;
    }
    const update = (): void => setAvailable(hasLocalVoice());
    update();
    s.addEventListener?.("voiceschanged", update);
    return () => s.removeEventListener?.("voiceschanged", update);
  }, []);
  return available;
}

export function useReadAloud(
  id: string,
  { client, homeVoice }: { client: ApiClient; homeVoice: boolean },
): { speaking: boolean; start(el: HTMLElement): void; stop(): void } {
  // Only this answer's own state: other bubbles do not re-render when it starts or stops.
  const speaking = useSyncExternalStore(subscribe, () => playingId === id, () => false);

  // An answer that unmounts (Regenerate, Edit, a version arrow) must not keep talking with no
  // button left to stop it.
  useEffect(
    () => () => {
      if (playingId === id) stopReadAloud();
    },
    [id],
  );

  const start = useCallback(
    (el: HTMLElement) => {
      // One player: starting here closes voice mode (its answer keeps streaming as text).
      voiceModeStop?.();
      const s = synth();
      if (!hasLocalVoice() && homeVoice) {
        startHome(id, el, client);
        return;
      }
      if (s === undefined) return;
      run += 1;
      const token = run;
      homeStop?.();
      homeStop = null;
      s.cancel();
      const voice = pickLocalVoice(s.getVoices(), navigator.language);
      if (voice === null) {
        // The voice list changed after the button rendered: never speak without a pinned voice.
        setPlaying(null);
        notifyError({ message: READ_ALOUD_FAILED_COPY, details: null, code: null, status: null });
        return;
      }
      const chunks = chunkForSpeech(speechTextFrom(el));
      if (chunks.length === 0) {
        setPlaying(null);
        return;
      }
      setPlaying(id);
      let toasted = false;
      chunks.forEach((chunk, i) => {
        const u = new SpeechSynthesisUtterance(chunk);
        u.voice = voice;
        u.lang = voice.lang;
        if (i === chunks.length - 1) {
          u.onend = () => {
            if (token === run) setPlaying(null);
          };
        }
        u.onerror = (e) => {
          if (token !== run) return;
          const reason = (e as SpeechSynthesisErrorEvent).error;
          const own = reason === "interrupted" || reason === "canceled";
          if (!own && !toasted) {
            toasted = true;
            notifyError({ message: READ_ALOUD_FAILED_COPY, details: null, code: null, status: null });
          }
          if (!own) {
            run += 1;
            s.cancel();
          }
          setPlaying(null);
        };
        s.speak(u);
      });
    },
    [id, client, homeVoice],
  );

  const stop = useCallback(() => {
    if (playingId === id) stopReadAloud();
  }, [id]);

  return { speaking, start, stop };
}

/** Read an answer with the household's voice: one fetch ahead, played in order. */
function startHome(id: string, el: HTMLElement, client: ApiClient): void {
  run += 1;
  const token = run;
  homeStop?.();
  homeStop = null;
  synth()?.cancel();
  const chunks = chunkForSpeech(speechTextFrom(el));
  const Ctor = contextConstructor();
  if (chunks.length === 0 || Ctor === undefined) {
    setPlaying(null);
    if (chunks.length > 0) notifyError({ message: READ_ALOUD_FAILED_COPY, details: null, code: null, status: null });
    return;
  }
  // Created inside the tap, so iOS unlocks it.
  const ctx = new Ctor();
  void ctx.resume().catch(() => undefined);
  const queue = createSpeechQueue({
    initialMode: "home",
    speak: (text, signal) => speakText(client, text, signal),
    decode: (buf) => ctx.decodeAudioData(buf),
    play: (buf, signal, o) => playBuffer(ctx, buf, signal, o),
    clock: () => ctx.currentTime,
  });
  const finish = (): void => {
    if (homeStop === stopHome) homeStop = null;
    void ctx.close().catch(() => undefined);
  };
  const stopHome = (): void => {
    queue.cancel();
    finish();
  };
  homeStop = stopHome;
  setPlaying(id);
  queue.onIdle(() => {
    if (token !== run) return;
    // The household's voice failed for every sentence: say so once, as the on-device path does.
    if (queue.mode !== "home") notifyError({ message: READ_ALOUD_FAILED_COPY, details: null, code: null, status: null });
    finish();
    setPlaying(null);
  });
  for (const c of chunks) queue.enqueue(c);
  queue.end();
}
