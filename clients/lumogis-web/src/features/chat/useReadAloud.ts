// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Read aloud" with the browser's own on-device voices (LUM-1047). One player per page
// (P10): starting one answer stops the other, and the page stops it on a chat change and on
// unmount. No server, no cloud voice: `utterance.voice` is always a `localService` voice,
// and when there is none the button is not rendered.

import { useCallback, useEffect, useState, useSyncExternalStore } from "react";

import { notifyError } from "@/copy/feedback";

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

export function stopReadAloud(): void {
  run += 1;
  synth()?.cancel();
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

export function useReadAloud(id: string): { speaking: boolean; start(el: HTMLElement): void; stop(): void } {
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
      const s = synth();
      if (s === undefined) return;
      run += 1;
      const token = run;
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
    [id],
  );

  const stop = useCallback(() => {
    if (playingId === id) stopReadAloud();
  }, [id]);

  return { speaking, start, stop };
}
