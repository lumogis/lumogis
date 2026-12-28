// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-653 — headless push-to-talk audio recorder (mic → Blob). Factored out of
// the old capture page so both capture upload and voice dictation share one
// MediaRecorder implementation. Records only; transcription lives in
// useVoiceDictation. Behaviour is preserved from QuickCapture, including the
// "no supported mime → refuse with guidance" path.

import { useCallback, useEffect, useRef, useState } from "react";

export type RecorderStatus = "idle" | "recording" | "error";

/** Ordered codec candidates; first supported wins. Empty string = none supported
 * (QuickCapture's convention — the caller refuses rather than recording). */
export function pickAudioMimeType(): string {
  if (typeof MediaRecorder === "undefined") return "";
  const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"];
  for (const c of candidates) {
    if (MediaRecorder.isTypeSupported(c)) return c;
  }
  return "";
}

/** The one refusal line: dictation and voice mode (LUM-1042) both show it. */
export const MIC_REFUSED_MSG = "Microphone permission denied or recording failed.";

const UNSUPPORTED_MSG =
  "Recording is not supported in this browser. Use an audio file instead.";

export interface UseAudioRecorder {
  status: RecorderStatus;
  /** MediaRecorder + getUserMedia are present in this environment. */
  supported: boolean;
  /** The page is not a secure context (plain HTTP off the host): browsers withhold the
   * microphone there, so `supported` is false too — this says why (LUM-995). */
  insecureContext: boolean;
  /** The live microphone stream while recording, else null (feeds the level meter). */
  stream: MediaStream | null;
  start: () => Promise<void>;
  /** Stop and resolve the recorded Blob (null when nothing was captured). */
  stop: () => Promise<Blob | null>;
  cancel: () => void;
  error: string | null;
}

/** Recording bitrate: 64 kbit/s keeps 20 minutes near 9.6 MB, under the 25 MB upload cap. */
const AUDIO_BITS_PER_SECOND = 64000;

export function useAudioRecorder(
  opts: {
    onError?: (msg: string) => void;
    /**
     * The component left while recording (nothing can intercept that exit). The recorder is
     * stopped and, once its last chunk has arrived, the Blob is handed here so the caller can
     * keep it (LUM-977 step 2b). The microphone is released either way.
     */
    onAbandoned?: (blob: Blob) => void;
  } = {},
): UseAudioRecorder {
  const { onError } = opts;
  const onAbandonedRef = useRef(opts.onAbandoned);
  onAbandonedRef.current = opts.onAbandoned;
  const [status, setStatus] = useState<RecorderStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const [stream, setStream] = useState<MediaStream | null>(null);

  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const mimeRef = useRef<string>("");
  // Synchronous guard against a double start/stop (state is async, so the
  // closure's `status` can still read "idle" on a second call in the same tick).
  const activeRef = useRef(false);
  // A start() takes a new generation; cancel() and unmount move it on. After the permission
  // prompt resolves, a start whose generation is stale releases its stream and records nothing
  // (a plain "mounted" boolean would let a cancelled first start win over a newer one).
  const generationRef = useRef(0);

  const supported =
    typeof MediaRecorder !== "undefined" &&
    typeof navigator !== "undefined" &&
    !!navigator.mediaDevices?.getUserMedia;

  // Same check as pwa/webPushBrowser.ts: only an explicit `false` counts.
  const insecureContext = typeof window !== "undefined" && window.isSecureContext === false;

  const stopTracks = useCallback(() => {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    setStream(null);
  }, []);

  const fail = useCallback(
    (msg: string) => {
      activeRef.current = false;
      stopTracks();
      recorderRef.current = null;
      setStatus("error");
      setError(msg);
      onError?.(msg);
    },
    [onError, stopTracks],
  );

  const start = useCallback(async () => {
    if (activeRef.current) return; // synchronous guard against double-start
    activeRef.current = true;
    const generation = ++generationRef.current;
    setError(null);
    const mime = pickAudioMimeType();
    if (!mime) {
      // Preserve QuickCapture's refuse-with-guidance behaviour — do not silently
      // fall back to a browser-default container the sidecar might reject.
      fail(UNSUPPORTED_MSG);
      return;
    }
    try {
      const media = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (generation !== generationRef.current) {
        media.getTracks().forEach((t) => t.stop());
        return;
      }
      streamRef.current = media;
      setStream(media);
      chunksRef.current = [];
      mimeRef.current = mime;
      const mr = new MediaRecorder(media, {
        mimeType: mime,
        audioBitsPerSecond: AUDIO_BITS_PER_SECOND,
      });
      recorderRef.current = mr;
      mr.ondataavailable = (ev) => {
        if (ev.data.size > 0) chunksRef.current.push(ev.data);
      };
      mr.onerror = () => fail("Recording failed.");
      mr.start();
      setStatus("recording");
    } catch {
      if (generation !== generationRef.current) return; // cancelled or superseded: not this start's error
      fail(MIC_REFUSED_MSG);
    }
  }, [fail]);

  const stop = useCallback(async (): Promise<Blob | null> => {
    activeRef.current = false;
    const mr = recorderRef.current;
    if (!mr || mr.state === "inactive") {
      setStatus("idle");
      return null;
    }
    // Await the final ondataavailable flush before reading chunks — assembling
    // synchronously after stop() drops the last chunk.
    await new Promise<void>((resolve) => {
      mr.addEventListener("stop", () => resolve(), { once: true });
      mr.stop();
    });
    stopTracks();
    recorderRef.current = null;
    setStatus("idle");
    const blob = new Blob(chunksRef.current, { type: mimeRef.current });
    chunksRef.current = [];
    return blob.size === 0 ? null : blob;
  }, [stopTracks]);

  const cancel = useCallback(() => {
    activeRef.current = false;
    generationRef.current += 1;
    const mr = recorderRef.current;
    if (mr && mr.state !== "inactive") {
      try {
        mr.stop();
      } catch {
        /* already stopped */
      }
    }
    stopTracks();
    recorderRef.current = null;
    chunksRef.current = [];
    setStatus("idle");
    setError(null);
  }, [stopTracks]);

  // Stop any live mic on unmount so a recording never outlives the component. A recording in
  // progress is handed to `onAbandoned` once its last chunk has arrived.
  useEffect(() => {
    return () => {
      generationRef.current += 1;
      activeRef.current = false;
      const mr = recorderRef.current;
      const stream = streamRef.current;
      if (mr && mr.state !== "inactive") {
        const chunks = chunksRef.current;
        const type = mimeRef.current;
        mr.addEventListener(
          "stop",
          () => {
            const blob = new Blob(chunks, { type });
            if (blob.size > 0) onAbandonedRef.current?.(blob);
          },
          { once: true },
        );
        try {
          mr.stop();
        } catch {
          /* noop */
        }
      }
      stream?.getTracks().forEach((t) => t.stop());
    };
  }, []);

  return { status, supported, insecureContext, stream, start, stop, cancel, error };
}
