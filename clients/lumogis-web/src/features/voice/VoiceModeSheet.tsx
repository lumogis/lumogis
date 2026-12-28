// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — the voice-mode sheet: a circle that follows the voice, one status line a screen
// reader announces, captions, End. The sheet is modal, so the chat behind it is visible but
// inert while it is open; its own captions and `role="status"` line carry what is said.

import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Switch } from "@/components/ui/switch";
import {
  VOICE_ANSWER_LABEL,
  VOICE_END,
  VOICE_HEARD_LABEL,
  VOICE_INTERRUPT,
  VOICE_SHEET_TITLE,
  VOICE_STATUS,
  VOICE_TEXT_ONLY,
  VOICE_TRY_AGAIN,
  VOICE_WEB_ON,
  VOICE_WEB_SWITCH,
} from "@/copy/voice";

import type { VoiceModeHandle } from "./useVoiceMode";

function reducedMotion(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-reduced-motion: reduce)").matches
    : false;
}

export function VoiceModeSheet({
  voice,
  webOn,
  webAvailable,
  onWebSearchChange,
}: {
  voice: VoiceModeHandle;
  /** The chat's "Search the web" is on: a spoken question would go to a search engine. */
  webOn: boolean;
  webAvailable: boolean;
  onWebSearchChange(on: boolean): void;
}): JSX.Element {
  const s = voice.snapshot;
  // Listening with the microphone still reopening looks and reads like starting.
  const shown = s.state === "listening" && !s.micReady ? "starting" : s.state;
  const status = s.state === "error" && s.error !== null ? s.error : shown === "off" ? "" : VOICE_STATUS[shown];
  const tappable = s.state === "thinking" || s.state === "speaking" || s.state === "transcribing";
  // The circle follows the voice in four steps (no inline style): still under reduced motion.
  const step = shown === "listening" && !reducedMotion() ? Math.min(3, Math.floor(s.level * 4)) : 0;
  const circleClass = [
    "flex size-40 shrink-0 items-center justify-center rounded-full border-2 p-0 transition-transform",
    ["scale-100", "scale-105", "scale-110", "scale-125"][step],
    shown === "listening" ? (s.heard ? "border-primary bg-primary/20" : "border-primary/60 bg-primary/10") : "",
    s.state === "thinking" || s.state === "transcribing"
      ? reducedMotion()
        ? "border-primary/60 bg-primary/10"
        : "animate-pulse border-primary/60 bg-primary/10"
      : "",
    s.state === "speaking" ? "border-primary bg-primary/10 ring-8 ring-primary/20" : "",
    shown === "error" || shown === "starting" ? "border-border bg-muted" : "",
  ].join(" ");

  return (
    <Sheet open={voice.isOpen} onOpenChange={(o) => !o && voice.close()}>
      <SheetContent
        side="bottom"
        data-testid="voice-sheet"
        className="data-[side=bottom]:h-[calc(100%-1.5rem)] min-[560px]:data-[side=bottom]:h-auto min-[560px]:data-[side=bottom]:max-w-xl"
      >
        <SheetHeader>
          <SheetTitle>{VOICE_SHEET_TITLE}</SheetTitle>
          <SheetDescription className="sr-only">{VOICE_SHEET_TITLE}</SheetDescription>
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-4">
          <div className="flex justify-center py-4">
            {tappable ? (
              <Button
                type="button"
                variant="ghost"
                data-testid="voice-circle"
                aria-label={s.state === "transcribing" ? VOICE_STATUS.transcribing : VOICE_INTERRUPT}
                className={circleClass}
                onClick={voice.interrupt}
              />
            ) : (
              <div data-testid="voice-circle" aria-hidden="true" className={circleClass} />
            )}
          </div>
          <p role="status" aria-live="polite" data-testid="voice-status" className="text-center text-base font-medium">
            {status}
          </p>
          {s.mode === "text" && s.state !== "starting" ? (
            <p data-testid="voice-text-only" className="text-center text-sm text-muted-foreground">
              {VOICE_TEXT_ONLY}
            </p>
          ) : null}
          {s.notice !== null ? (
            <p data-testid="voice-notice" className="text-center text-sm text-muted-foreground">
              {s.notice}
            </p>
          ) : null}
          {webOn ? (
            <div data-testid="voice-web" className="flex items-center justify-center gap-3 text-sm">
              <span>{VOICE_WEB_ON}</span>
              {webAvailable ? (
                <Switch
                  size="sm"
                  checked={webOn}
                  aria-label={VOICE_WEB_SWITCH}
                  onCheckedChange={(on) => onWebSearchChange(on)}
                />
              ) : null}
            </div>
          ) : null}
          {s.transcript !== "" ? (
            <p data-testid="voice-heard" className="text-sm">
              <span className="font-medium">{VOICE_HEARD_LABEL}: </span>
              {s.transcript}
            </p>
          ) : null}
          {s.answerText !== "" ? (
            <p data-testid="voice-answer" className="text-sm text-muted-foreground">
              <span className="font-medium">{VOICE_ANSWER_LABEL}: </span>
              {s.answerText}
            </p>
          ) : null}
        </div>
        <div className="flex items-center justify-center gap-2 px-4 pb-2">
          {s.state === "error" && !s.fatal ? (
            <Button type="button" variant="outline" data-testid="voice-try-again" onClick={voice.tryAgain}>
              {VOICE_TRY_AGAIN}
            </Button>
          ) : null}
          <Button type="button" data-testid="voice-end" onClick={voice.close}>
            {VOICE_END}
          </Button>
        </div>
      </SheetContent>
    </Sheet>
  );
}
