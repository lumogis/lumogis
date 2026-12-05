// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1047 (P3): the composer is a pill on a phone. The form is the `@container`; its grid
// is ONE DOM for both layouts. In a container 312-559 px wide it is one row of named areas
// (attach, text, chip, voice, send), so an absent paperclip, chip or microphone leaves an
// empty 0 px track instead of shifting the other cells, and Send/Stop stay at the right
// edge. 312 px is the width at which all five controls fit with the text box at its 120 px
// floor (4 x 44 px buttons or chip floors + 120 + 4 gaps of 3.75 px); the container is
// measured on its CONTENT box, so a 390 px phone (about 340-347 px) sits well inside it. Outside that range (a 320 px screen, page zoom, or a wide screen) it is two rows:
// the text above; attach and the chip left, Dictate and Send right. Widths are in px: the
// root font is 15 px, so rem would not match the arithmetic in the plan.

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  type ClipboardEvent,
  type FormEvent,
  type MouseEvent,
  type ReactNode,
  type Ref,
} from "react";
import { ArrowUp, Square } from "lucide-react";

import { Button } from "./ui/button";
import { VoiceDictationButton } from "./VoiceDictationButton";
import { cn } from "@/lib/utils";

export interface ChatComposerProps {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  streaming?: boolean;
  onStop?: () => void;
  disabled?: boolean;
  sendDisabled?: boolean;
  placeholder?: string;
  label?: string;
  showLabel?: boolean;
  minRows?: number;
  maxRows?: number;
  textareaRef?: Ref<HTMLTextAreaElement>;
  describedBy?: string;
  className?: string;
  /** When provided, a dictation button appears in the actions row and inserts
   * the transcript at the caret. The host supplies the transcribe fn (bound to
   * its ApiClient) so this shared component stays context-free (LUM-653). */
  voiceTranscribe?: (blob: Blob) => Promise<string>;
  /** Left side of the composer's bottom row, e.g. the model chip (LUM-993 Decision 9). */
  modelSlot?: ReactNode;
  /** Above the textarea, inside the card: the attachment chips (LUM-1017). */
  attachmentsSlot?: ReactNode;
  /** Bottom row, left of `modelSlot`: the paperclip (LUM-1017). */
  attachButton?: ReactNode;
  /** How many files are attached. A message may be only files, so Send needs text OR a file. */
  attachmentCount?: number;
  /**
   * Files pasted with no text (a screenshot, a copied image). A paste that carries text stays
   * a text paste and never reaches this: a table copied from Excel, Word or Sheets also holds
   * a rendered picture, which must not become a chip.
   */
  onPasteFiles?: (files: File[]) => void;
}

export function ChatComposer({
  id = "lumogis-chat-input",
  value,
  onChange,
  onSubmit,
  streaming = false,
  onStop,
  disabled = false,
  sendDisabled = false,
  placeholder = "Message Lumogis",
  label = "Message",
  showLabel = false,
  minRows = 1,
  maxRows = 8,
  textareaRef,
  describedBy,
  className,
  voiceTranscribe,
  modelSlot,
  attachmentsSlot,
  attachButton,
  attachmentCount = 0,
  onPasteFiles,
}: ChatComposerProps): JSX.Element {
  const localRef = useRef<HTMLTextAreaElement | null>(null);
  const ref = textareaRef ?? localRef;
  // Caret to restore AFTER the controlled value commits — a synchronous
  // selectionStart set right after onChange is overwritten on re-render.
  const pendingCaretRef = useRef<number | null>(null);

  const elFromRef = useCallback(
    (): HTMLTextAreaElement | null =>
      ref && typeof ref === "object" && "current" in ref ? ref.current : null,
    [ref],
  );

  const insertTranscript = useCallback(
    (text: string) => {
      if (text.length === 0) return;
      const el = elFromRef();
      // Splice into the LIVE textarea value (not the closure's `value`) so a
      // transcript that resolves after the user kept typing during the async
      // transcription doesn't clobber those edits.
      const current = el?.value ?? value;
      if (el && el.selectionStart != null) {
        const start = el.selectionStart;
        const end = el.selectionEnd ?? start;
        const next = current.slice(0, start) + text + current.slice(end);
        pendingCaretRef.current = start + text.length;
        onChange(next);
      } else {
        onChange(current + text);
      }
    },
    [value, onChange, elFromRef],
  );

  useLayoutEffect(() => {
    const caret = pendingCaretRef.current;
    if (caret == null) return;
    pendingCaretRef.current = null;
    const el = elFromRef();
    if (el) {
      el.focus();
      try {
        el.setSelectionRange(caret, caret);
      } catch {
        /* selection unsupported (jsdom edge) */
      }
    }
    // Runs after the controlled value has committed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  const resize = useCallback(() => {
    const el =
      ref && typeof ref === "object" && "current" in ref ? ref.current : null;
    if (!el) return;
    el.style.height = "auto";
    const lineHeight = parseFloat(getComputedStyle(el).lineHeight) || 22;
    const maxHeight = lineHeight * maxRows;
    const minHeight = lineHeight * minRows;
    const next = Math.min(Math.max(el.scrollHeight, minHeight), maxHeight);
    el.style.height = `${next}px`;
  }, [maxRows, minRows, ref]);

  useEffect(() => {
    resize();
  }, [value, resize]);

  // LUM-1017: a message may be only files.
  const hasContent = value.trim().length > 0 || attachmentCount > 0;

  const handleSubmit = (e: FormEvent<HTMLFormElement>): void => {
    e.preventDefault();
    if (streaming) return;
    if (!hasContent || disabled || sendDisabled) return;
    onSubmit();
  };

  const canSend = !sendDisabled && !disabled && hasContent;

  // LUM-1047 (verify-plan): Send and Stop never take focus from the text box on press. On a
  // touch screen the tab bar is hidden while a text box has focus (tokens.css, LUM-993). A
  // press that moved focus to the button brought the bar back, the composer jumped up 60 px
  // between press and release, and the tap was lost (Chromium/Android focuses a tapped button;
  // iOS does not). Keyboard focus and activation are unchanged.
  const keepTextFocus = (e: MouseEvent<HTMLButtonElement>): void => e.preventDefault();

  const handlePaste = (e: ClipboardEvent<HTMLTextAreaElement>): void => {
    if (!onPasteFiles) return;
    const data = e.clipboardData;
    // Any text means a text paste; files that ride along are ignored.
    if (data.getData("text/plain").length > 0) return;
    if (data.files.length === 0) return;
    e.preventDefault();
    onPasteFiles(Array.from(data.files));
  };

  // LUM-993: one rounded card. The textarea grows to `maxRows`. See the header for the grid:
  // one row of named areas on a phone, two rows otherwise. Enter sends, Shift+Enter makes a
  // new line.
  // Tailwind finds a class only as a COMPLETE token in the source, so every one-row class is
  // written out in full below; never build them with string concatenation.
  return (
    <form
      data-slot="chat-composer"
      className={cn(
        "@container flex w-full flex-col gap-1 rounded-[28px] border border-input bg-card p-1.5 shadow-sm transition-shadow focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/30",
        className,
      )}
      onSubmit={handleSubmit}
    >
      <label htmlFor={id} className={showLabel ? "px-2 pt-1 text-xs font-medium text-muted-foreground" : "sr-only"}>
        {label}
      </label>
      {attachmentsSlot}
      <div
        data-testid="composer-grid"
        className={cn(
          "grid items-end gap-1 [grid-template-columns:1fr_auto] [grid-template-areas:'text_text'_'left_right']",
          "@min-[312px]:@max-[559px]:[grid-template-columns:auto_minmax(120px,1fr)_auto_auto_auto]",
          "@min-[312px]:@max-[559px]:[grid-template-areas:'attach_text_chip_voice_send']",
        )}
      >
        <textarea
          ref={ref}
          id={id}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          rows={minRows}
          // Typeable while an answer streams (LUM-1015); sending stays off until it ends.
          disabled={disabled}
          aria-describedby={describedBy}
          onPaste={handlePaste}
          className={cn(
            "w-full min-w-[120px] resize-none border-0 bg-transparent px-2 py-1.5 text-base leading-6 text-foreground outline-none [grid-area:text] placeholder:text-muted-foreground disabled:opacity-60 md:text-sm",
            "@min-[312px]:@max-[559px]:py-2.5",
          )}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              if (!streaming && !disabled && !sendDisabled && hasContent) {
                e.currentTarget.form?.requestSubmit();
              }
            }
          }}
        />
        {/* Two rows: a flex box (attach, chip). One row: `contents`, so the children are grid
            cells and use their own area names. An area class has no effect inside a flex box. */}
        <div className={cn("flex min-w-0 items-center gap-1 [grid-area:left]", "@min-[312px]:@max-[559px]:contents")}>
          {attachButton ? <div className="flex items-center [grid-area:attach]">{attachButton}</div> : null}
          {modelSlot ? (
            <div
              className={cn(
                "min-w-0 [grid-area:chip]",
                "@min-[312px]:@max-[559px]:min-w-[44px] @min-[312px]:@max-[559px]:max-w-[96px] @min-[312px]:@max-[559px]:overflow-hidden",
              )}
            >
              {modelSlot}
            </div>
          ) : null}
        </div>
        <div className={cn("flex items-center gap-1 [grid-area:right]", "@min-[312px]:@max-[559px]:contents")}>
          {voiceTranscribe && !streaming ? (
            <VoiceDictationButton
              compact
              transcribe={voiceTranscribe}
              onTranscript={insertTranscript}
              disabled={disabled}
              className="[grid-area:voice]"
            />
          ) : null}
          {/* Separate keys, so Stop and Send are two DOM nodes. As one reused node, a Stop click
              turned it into type="submit" before the click's default action and sent the message
              again (LUM-1011, chat_journey.spec.ts C2). */}
          {streaming ? (
            <Button
              key="stop"
              type="button"
              variant="outline"
              size="icon"
              className="rounded-full [grid-area:send]"
              onMouseDown={keepTextFocus}
              onClick={onStop}
              aria-label="Stop"
            >
              <Square className="fill-current" aria-hidden="true" />
            </Button>
          ) : (
            <Button
              key="send"
              type="submit"
              size="icon"
              className="rounded-full [grid-area:send]"
              disabled={!canSend}
              onMouseDown={keepTextFocus}
              aria-label="Send"
            >
              <ArrowUp aria-hidden="true" />
            </Button>
          )}
        </div>
      </div>
    </form>
  );
}
