// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-653 — reusable push-to-talk dictation button. Thin view over
// useVoiceDictation; renders null when the browser lacks MediaRecorder/getUserMedia
// (capability gate). The transcribe function is injected by the host so this
// component stays context-free and host-agnostic (chat, email, future compose).
//
// LUM-995 — says what is happening in visible text (role="status"): "Listening…" with
// a level meter while recording, the reason when a transcription fails, and why the
// button is disabled on a plain-HTTP page (browsers withhold the microphone there).
//
// LUM-1047 (P13) — `compact`: an icon-only button for the chat composer's one phone row. The
// status line becomes a small bubble above the button, shown only while it has text; an error
// or the insecure-origin sentence stays on screen for 6 s, then leaves the screen but stays in
// the live region for screen readers. On a plain-HTTP page the compact button is
// `aria-disabled` (not `disabled`), so it stays tappable and focusable: a tap shows the reason.

import { Mic, Square } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import { cn } from "@/lib/utils";

import { useAudioLevel } from "../hooks/useAudioLevel";
import { useVoiceDictation } from "../hooks/useVoiceDictation";
import { Button } from "./Button";
import { Button as UiButton } from "./ui/button";

const BUBBLE_MS = 6000;

const INSECURE_SENTENCE =
  "Voice input needs the secure address. Ask whoever runs Lumogis to turn it on in Admin → Secure address.";

function MicIcon(): JSX.Element {
  return (
    <svg
      width={16}
      height={16}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <path d="M12 3a3 3 0 0 1 3 3v5a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3z" />
      <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
    </svg>
  );
}

const bubbleClass =
  "absolute bottom-full right-0 mb-1 inline-flex max-w-[240px] items-center gap-1.5 rounded-md bg-card px-2 py-1 text-xs text-foreground shadow-sm";

export interface VoiceDictationButtonProps {
  transcribe: (blob: Blob) => Promise<string>;
  onTranscript: (text: string) => void;
  onError?: (msg: string) => void;
  /** Fired with true while recording or transcribing, false when idle — lets a
   * host gate other actions (e.g. an email composer's Review button). */
  onBusyChange?: (busy: boolean) => void;
  disabled?: boolean;
  title?: string;
  className?: string;
  /** Icon-only, with the status in a bubble above (the chat composer). Default false. */
  compact?: boolean;
}

export function VoiceDictationButton({
  transcribe,
  onTranscript,
  onError,
  onBusyChange,
  disabled = false,
  title,
  className,
  compact = false,
}: VoiceDictationButtonProps): JSX.Element | null {
  const { status, supported, insecureContext, stream, start, stop, error } = useVoiceDictation({
    transcribe,
    onTranscript,
    onError,
  });
  const level = useAudioLevel(stream);

  const busy = status === "recording" || status === "transcribing";

  useEffect(() => {
    onBusyChange?.(busy);
  }, [busy, onBusyChange]);

  // Compact bubble: an error is shown for BUBBLE_MS; a tap on the insecure button shows its reason.
  const [errorShown, setErrorShown] = useState(false);
  const [insecureText, setInsecureText] = useState("");
  const [insecureShown, setInsecureShown] = useState(false);
  const insecureTimer = useRef<number | null>(null);
  const insecureFrame = useRef<number | null>(null);
  const describedId = useId();

  useEffect(() => {
    if (error === null || error === undefined || error === "") {
      setErrorShown(false);
      return;
    }
    setErrorShown(true);
    const t = window.setTimeout(() => setErrorShown(false), BUBBLE_MS);
    return () => window.clearTimeout(t);
  }, [error]);

  useEffect(
    () => () => {
      if (insecureTimer.current !== null) window.clearTimeout(insecureTimer.current);
      if (insecureFrame.current !== null) window.cancelAnimationFrame(insecureFrame.current);
    },
    [],
  );

  // A second tap restarts the 6 s timer and re-announces: `role="status"` only announces a
  // change, so the text is emptied first and set again on the next animation frame.
  const explainInsecure = useCallback(() => {
    if (insecureTimer.current !== null) window.clearTimeout(insecureTimer.current);
    if (insecureFrame.current !== null) window.cancelAnimationFrame(insecureFrame.current);
    setInsecureText("");
    setInsecureShown(true);
    insecureFrame.current = window.requestAnimationFrame(() => {
      insecureFrame.current = null;
      setInsecureText(INSECURE_SENTENCE);
    });
    insecureTimer.current = window.setTimeout(() => setInsecureShown(false), BUBBLE_MS);
  }, []);

  // Before the capability gate: an insecure page has no navigator.mediaDevices either,
  // and a disabled button with a reason beats a button that silently vanishes.
  if (compact && insecureContext) {
    return (
      <span className={cn("relative inline-flex", className)} data-testid="voice-dictation">
        <UiButton
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Dictate"
          aria-disabled="true"
          aria-describedby={describedId}
          title={title}
          className="opacity-60"
          onClick={explainInsecure}
        >
          <Mic aria-hidden="true" />
        </UiButton>
        <span id={describedId} className="sr-only">
          {INSECURE_SENTENCE}
        </span>
        <span
          role="status"
          aria-live="polite"
          className={cn(bubbleClass, !insecureShown && "sr-only")}
        >
          {insecureShown ? insecureText : ""}
        </span>
      </span>
    );
  }
  if (insecureContext) {
    return (
      <span
        className={cn("inline-flex flex-wrap items-center gap-2", className)}
        data-testid="voice-dictation"
      >
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label="Dictate"
          disabled
          title={title}
        >
          <MicIcon />
          Dictate
        </Button>
        <span role="status" className="text-sm text-muted-foreground">
          Voice input needs the secure address. Ask whoever runs Lumogis to turn it on in Admin
          → Secure address.
        </span>
      </span>
    );
  }
  if (!supported) return null;

  const recording = status === "recording";
  const transcribing = status === "transcribing";

  if (compact) {
    const hasError = !recording && error !== null && error !== undefined && error !== "";
    return (
      <span className={cn("relative inline-flex", className)} data-testid="voice-dictation">
        <UiButton
          type="button"
          variant="ghost"
          size="icon"
          aria-pressed={recording}
          aria-label={recording ? "Stop dictation" : "Dictate"}
          title={title ?? error ?? undefined}
          disabled={disabled || transcribing}
          aria-busy={transcribing || undefined}
          className={cn(recording && "ring-2 ring-primary motion-safe:animate-pulse")}
          onClick={() => {
            if (recording) void stop();
            else void start();
          }}
        >
          {recording ? <Square className="fill-current" aria-hidden="true" /> : <Mic aria-hidden="true" />}
        </UiButton>
        {/* One live region that stays mounted. Visible as a bubble only while it has text:
            "Listening…" while recording, an error for a few seconds; then it keeps the text for
            screen readers only. */}
        <span
          role="status"
          aria-live="polite"
          className={cn(bubbleClass, !recording && !transcribing && !(hasError && errorShown) && "sr-only")}
        >
          {recording ? (
            <>
              {level === null ? (
                <span
                  aria-hidden
                  data-testid="voice-level"
                  data-static
                  className="size-2 rounded-full bg-primary motion-safe:animate-pulse"
                />
              ) : (
                <span aria-hidden data-testid="voice-level" className="h-2 w-10 overflow-hidden rounded-full bg-muted">
                  <span
                    className="block h-full origin-left bg-primary transition-transform motion-reduce:transition-none"
                    style={{ transform: `scaleX(${level})` }}
                  />
                </span>
              )}
              Listening…
            </>
          ) : transcribing ? (
            "Transcribing…"
          ) : hasError ? (
            error
          ) : null}
        </span>
      </span>
    );
  }

  return (
    <span
      className={cn("inline-flex flex-wrap items-center gap-2", className)}
      data-testid="voice-dictation"
    >
      <Button
        type="button"
        variant="ghost"
        size="sm"
        aria-pressed={recording}
        aria-label={recording ? "Stop dictation" : "Dictate"}
        title={title ?? error ?? undefined}
        disabled={disabled || transcribing}
        onClick={() => {
          if (recording) void stop();
          else void start();
        }}
      >
        <MicIcon />
        {recording ? "Stop" : transcribing ? "…" : "Dictate"}
      </Button>
      {/* One live region that stays mounted, so screen readers announce what changes in it. */}
      <span
        role="status"
        aria-live="polite"
        className={cn(
          "inline-flex items-center gap-1.5 text-sm",
          recording ? "text-muted-foreground" : "text-destructive",
        )}
      >
        {recording ? (
          <>
            {level === null ? (
              <span
                aria-hidden
                data-testid="voice-level"
                data-static
                className="size-2 rounded-full bg-primary motion-safe:animate-pulse"
              />
            ) : (
              <span
                aria-hidden
                data-testid="voice-level"
                className="h-2 w-10 overflow-hidden rounded-full bg-muted"
              >
                <span
                  className="block h-full origin-left bg-primary transition-transform motion-reduce:transition-none"
                  style={{ transform: `scaleX(${level})` }}
                />
              </span>
            )}
            Listening…
          </>
        ) : (
          (error ?? null)
        )}
      </span>
    </span>
  );
}
