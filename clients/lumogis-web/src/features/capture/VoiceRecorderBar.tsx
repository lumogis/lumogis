// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The bar under the note (LUM-977 step 2b): Checklist, Camera (touch screens), Photos and Voice. They work
// before the note has any words. The hidden file inputs are always mounted, outside any layer, and
// `click()`ed synchronously in the tap handler (iOS drops `change` otherwise; the AddMenu rule).
// Where the browser withholds the microphone (plain HTTP), Voice picks an audio file instead.

import { Camera, Image as ImageIcon, ListTodo, Mic, Square } from "lucide-react";
import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";

import { Button } from "../../components/ui/button";
import { useAudioRecorder } from "../../hooks/useAudioRecorder";
import { AUDIO_ACCEPT, IMAGE_ACCEPT, normalizeAudioMime } from "./noteMedia";

/** A recording stops by itself here; at 64 kbit/s that is about 9.6 MB, under the 25 MB cap. */
export const MAX_RECORDING_SECONDS = 20 * 60;

export interface VoiceRecorderHandle {
  /** True while the microphone is recording. */
  isRecording(): boolean;
  /** Stop now; hand the recording on (`keep`) or drop it. The microphone is released either way. */
  finish(keep: boolean): Promise<void>;
}

export interface VoiceRecorderBarProps {
  /** Turn the note into a checklist; the button comes first and is pressed while it is one. */
  onChecklist?: () => void;
  checklistActive?: boolean;
  onPhotos: (files: File[]) => void;
  /** A finished recording, with its base MIME type. */
  onRecording: (blob: Blob, mimeType: string) => void | Promise<void>;
  /** A picked audio file, with its normalised MIME type (or null when the type is not accepted). */
  onAudioFile: (file: File, mimeType: string | null) => void;
  /** The recorder was left while recording (nothing could intercept): keep what was recorded. */
  onAbandoned?: (blob: Blob, mimeType: string) => void;
  disabled?: boolean;
  disabledReason?: string;
}

function clock(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function isTouchScreen(): boolean {
  if (typeof window === "undefined") return false;
  return window.matchMedia?.("(pointer: coarse)").matches === true || "ontouchstart" in window;
}

export const VoiceRecorderBar = forwardRef<VoiceRecorderHandle, VoiceRecorderBarProps>(function VoiceRecorderBar(
  {
    onChecklist,
    checklistActive = false,
    onPhotos,
    onRecording,
    onAudioFile,
    onAbandoned,
    disabled = false,
    disabledReason,
  },
  ref,
): JSX.Element {
  const cameraRef = useRef<HTMLInputElement | null>(null);
  const photosRef = useRef<HTMLInputElement | null>(null);
  const audioRef = useRef<HTMLInputElement | null>(null);
  const recorder = useAudioRecorder({
    onAbandoned: (blob) => onAbandoned?.(blob, normalizeAudioMime(blob.type) ?? "audio/webm"),
  });
  const [seconds, setSeconds] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const recording = recorder.status === "recording";

  const stopAndKeep = useCallback(async (): Promise<void> => {
    const blob = await recorder.stop();
    setSeconds(0);
    if (blob) await onRecording(blob, normalizeAudioMime(blob.type) ?? "audio/webm");
  }, [recorder, onRecording]);

  useImperativeHandle(
    ref,
    () => ({
      isRecording: () => recording,
      finish: async (keep: boolean) => {
        if (keep) await stopAndKeep();
        else {
          recorder.cancel();
          setSeconds(0);
        }
      },
    }),
    [recording, recorder, stopAndKeep],
  );

  useEffect(() => {
    if (!recording) return;
    const id = setInterval(() => setSeconds((n) => n + 1), 1000);
    return () => clearInterval(id);
  }, [recording]);

  useEffect(() => {
    if (recording && seconds >= MAX_RECORDING_SECONDS) {
      setNotice("Recording stopped at 20 minutes.");
      void stopAndKeep();
    }
  }, [recording, seconds, stopAndKeep]);

  const canRecord = recorder.supported && !recorder.insecureContext;
  const reason = disabled ? disabledReason : undefined;

  const pickPhotos = (e: React.ChangeEvent<HTMLInputElement>): void => {
    const files = Array.from(e.target.files ?? []);
    e.target.value = "";
    if (files.length > 0) onPhotos(files);
  };

  const pickAudio = (e: React.ChangeEvent<HTMLInputElement>): void => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (file) onAudioFile(file, normalizeAudioMime(file.type));
  };

  const onVoice = (): void => {
    setNotice(null);
    if (!canRecord) {
      audioRef.current?.click(); // synchronous, inside the tap
      return;
    }
    if (recording) void stopAndKeep();
    else void recorder.start();
  };

  const btn = "h-[44px] min-w-[44px] shrink-0 gap-1.5";
  return (
    <div
      data-testid="note-bar"
      className="flex flex-wrap items-center gap-2 border-t bg-background py-2"
      aria-label="Add to this note"
      role="group"
    >
      <input
        ref={cameraRef}
        type="file"
        accept={IMAGE_ACCEPT}
        capture="environment"
        className="hidden"
        data-testid="note-camera-input"
        onChange={pickPhotos}
      />
      <input
        ref={photosRef}
        type="file"
        accept={IMAGE_ACCEPT}
        multiple
        className="hidden"
        data-testid="note-photos-input"
        onChange={pickPhotos}
      />
      <input
        ref={audioRef}
        type="file"
        accept={AUDIO_ACCEPT}
        className="hidden"
        data-testid="note-audio-input"
        onChange={pickAudio}
      />

      {onChecklist ? (
        <Button
          type="button"
          variant="outline"
          className={btn}
          disabled={disabled || checklistActive}
          aria-label="Checklist"
          aria-pressed={checklistActive}
          onClick={onChecklist}
        >
          <ListTodo aria-hidden="true" />
          <span className="hidden sm:inline">Checklist</span>
        </Button>
      ) : null}
      {isTouchScreen() ? (
        <Button
          type="button"
          variant="outline"
          className={btn}
          disabled={disabled || recording}
          aria-label="Camera"
          onClick={() => cameraRef.current?.click()}
        >
          <Camera aria-hidden="true" />
          <span className="hidden sm:inline">Camera</span>
        </Button>
      ) : null}
      <Button
        type="button"
        variant="outline"
        className={btn}
        disabled={disabled || recording}
        aria-label="Photos"
        onClick={() => photosRef.current?.click()}
      >
        <ImageIcon aria-hidden="true" />
        <span className="hidden sm:inline">Photos</span>
      </Button>
      <Button
        type="button"
        variant={recording ? "destructive" : "outline"}
        className={btn}
        disabled={disabled}
        aria-label={recording ? "Stop" : "Voice"}
        onClick={onVoice}
      >
        {recording ? <Square aria-hidden="true" /> : <Mic aria-hidden="true" />}
        <span className={recording ? "" : "hidden sm:inline"}>{recording ? "Stop" : "Voice"}</span>
      </Button>

      {recording ? (
        <span className="inline-flex items-center gap-1.5 text-sm" role="status" data-testid="recording-status">
          <span aria-hidden="true" className="size-2.5 rounded-full bg-destructive" />
          Recording {clock(seconds)}
        </span>
      ) : null}
      {notice ? <span className="text-sm text-muted-foreground">{notice}</span> : null}
      {reason ? <span className="text-sm text-muted-foreground">{reason}</span> : null}
      {!reason && !canRecord && !recording ? (
        <span className="text-sm text-muted-foreground" data-testid="voice-fallback-reason">
          {recorder.insecureContext
            ? "Recording needs a secure (HTTPS) connection. Voice picks an audio file instead."
            : "Recording isn't supported in this browser. Voice picks an audio file instead."}
        </span>
      ) : null}
      {recorder.error ? <span className="text-sm text-destructive">{recorder.error}</span> : null}
    </div>
  );
});
