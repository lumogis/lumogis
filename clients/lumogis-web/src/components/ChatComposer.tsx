// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1047 (P3), amended by the iPhone-check fix pass (ADR 301 as amended by the LUM-1035 ADR):
// the composer is a pill on a phone. The form is the `@container`; its grid is ONE DOM for
// every layout, with named areas (text, attach, chip, voice, send).
//
// Rest and open (`form[data-state]`). Below 560 px the box rests as one slim row: attach, text,
// voice, send. The model chip stays in the DOM but is visually hidden (`sr-only`), so Tab and
// VoiceOver still reach it. It opens to two rows (the text above; attach and the chip left,
// Dictate and Send right) while the text box or the model <select> has focus, while there is
// text or a file, or when the host asks (`showModelAtRest`, e.g. a model error). At 560 px and
// up it is always the two-row layout with the chip shown.
// - Only the text box and the select open the box, one animation frame late, so the tap that
//   focused it finishes on the layout it started on. A tapped button ("+", Dictate, Send) does
//   not open it: Android Chromium focuses a button on pointer-down, and opening then would move
//   the button to row 2 before pointer-up and lose the tap.
// - Any focus still inside the form keeps it open. It closes REST_DELAY_MS after focus leaves,
//   the same 350 ms the tab bar waits (tokens.css), so a tap outside lands before the layout
//   changes. The deferred `activeElement` check covers iOS, where `relatedTarget` is often null
//   when a <select> takes focus.
// - A composer with no second-row control (no attach, no chip: document chat with one model)
//   never opens; there is nothing for row 2.
// The rest row needs a 264 px content box: 3 x 44 px buttons + the 120 px text floor + 3 gaps of
// 3.75 px (263.25), so a 320 px screen gets it too. Below that the rest state is two rows.
// Widths are in px: the root font is 15 px, so rem would not match the arithmetic.

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ClipboardEvent,
  type FocusEvent,
  type FormEvent,
  type MouseEvent,
  type ReactNode,
  type Ref,
} from "react";
import { ArrowUp, AudioLines, Square } from "lucide-react";

import { Button } from "./ui/button";
import { VoiceDictationButton } from "./VoiceDictationButton";
import { TALK_ARIA_LABEL, TALK_LABEL } from "@/copy/voice";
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
  /** LUM-1042: opens voice mode ("Talk"). Absent: no button. Hidden while dictation records. */
  onTalk?: () => void;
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
  /**
   * Keep the phone composer open (two rows, model chip shown) even at rest — e.g. while the
   * model list failed, so its error and Retry stay visible. No effect at ≥ 560 px.
   */
  showModelAtRest?: boolean;
}

/** Collapse after the same 350 ms the tab bar waits (tokens.css): both layout changes land after the tap's click. */
export const REST_DELAY_MS = 350;

type PendingTimer = { kind: "raf"; id: number } | { kind: "timeout"; id: ReturnType<typeof setTimeout> };

export function ChatComposer({
  id = "lumogis-chat-input",
  value,
  onChange,
  onSubmit,
  streaming = false,
  onStop,
  disabled = false,
  sendDisabled = false,
  placeholder = "Ask Lumogis",
  label = "Message",
  showLabel = false,
  minRows = 1,
  maxRows = 8,
  textareaRef,
  describedBy,
  className,
  voiceTranscribe,
  onTalk,
  modelSlot,
  attachmentsSlot,
  attachButton,
  attachmentCount = 0,
  onPasteFiles,
  showModelAtRest = false,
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

  // LUM-1017: a message may be only files.
  const hasContent = value.trim().length > 0 || attachmentCount > 0;

  const handleSubmit = (e: FormEvent<HTMLFormElement>): void => {
    e.preventDefault();
    if (streaming) return;
    if (!hasContent || disabled || sendDisabled) return;
    onSubmit();
  };

  const canSend = !sendDisabled && !disabled && hasContent;

  // Rest and open (see the header). One pending timer at a time: an open (one frame) or a close
  // (REST_DELAY_MS); every schedule cancels the previous one, and unmount cancels it.
  const formRef = useRef<HTMLFormElement | null>(null);
  const [focusOpen, setFocusOpen] = useState(false);
  // LUM-1042: one owner of the microphone: Talk hides while dictation records.
  const [dictating, setDictating] = useState(false);
  const timerRef = useRef<PendingTimer | null>(null);
  const cancelTimer = useCallback(() => {
    const t = timerRef.current;
    if (t === null) return;
    if (t.kind === "raf") cancelAnimationFrame(t.id);
    else clearTimeout(t.id);
    timerRef.current = null;
  }, []);
  useEffect(() => cancelTimer, [cancelTimer]);
  // A focused text box that becomes disabled fires no blur in Chromium.
  useEffect(() => {
    if (!disabled) return;
    cancelTimer();
    setFocusOpen(false);
  }, [disabled, cancelTimer]);

  const focusInside = (): boolean => formRef.current?.contains(document.activeElement) ?? false;
  /** Focus is on a control that opens the box (the text box or the model select), inside this form. */
  const focusOnOpener = (): boolean => {
    const el = document.activeElement;
    return (el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) && focusInside();
  };

  const handleFocus = (e: FocusEvent<HTMLFormElement>): void => {
    if (e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLSelectElement) {
      cancelTimer();
      const id = requestAnimationFrame(() => {
        timerRef.current = null;
        // Focus may have moved on to a button in the same frame; only an opener opens the box.
        if (focusOnOpener()) setFocusOpen(true);
      });
      timerRef.current = { kind: "raf", id };
    } else if (timerRef.current?.kind === "timeout") {
      // Focus moved to a button inside the form: cancel a pending close, open nothing.
      cancelTimer();
    }
  };

  const handleBlur = (e: FocusEvent<HTMLFormElement>): void => {
    if (e.relatedTarget instanceof Node && e.currentTarget.contains(e.relatedTarget)) return;
    cancelTimer();
    const id = setTimeout(() => {
      timerRef.current = null;
      if (!focusInside()) setFocusOpen(false);
    }, REST_DELAY_MS);
    timerRef.current = { kind: "timeout", id };
  };

  const hasSecondRow = attachButton != null || modelSlot != null;
  const open = hasSecondRow && (focusOpen || hasContent || showModelAtRest);

  // The height is measured, so it is measured again whenever the padding can change without a
  // new value: rest ↔ open, and a width crossing 560 px (a phone turned sideways), where the
  // container query switches the padding. A height kept from the open box left the resting text
  // ~5 px below Send (LUM-1047 fix pass 2). A layout effect, so no frame shows the old height.
  useLayoutEffect(() => {
    resize();
  }, [value, open, resize]);
  useEffect(() => {
    const form = formRef.current;
    if (form === null || typeof ResizeObserver === "undefined") return undefined;
    // Width only: the textarea's own growth changes the form's height and must not loop.
    let lastWidth: number | null = null;
    const observer = new ResizeObserver((entries) => {
      const width = entries[entries.length - 1]?.contentRect.width ?? null;
      if (width === null) return;
      const changed = lastWidth !== null && width !== lastWidth;
      lastWidth = width;
      if (changed) resize();
    });
    observer.observe(form);
    return () => observer.disconnect();
  }, [resize]);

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
  // one row at rest on a phone, two rows when open or wide. Enter sends, Shift+Enter makes a
  // new line.
  // Tailwind finds a class only as a COMPLETE token in the source, so every rest-only class is
  // written out in full below; never build them with string concatenation.
  // The focus ring is for fine pointers only; on a touch screen the darker border is the focus
  // indicator (`:focus-visible` cannot tell a tap from a Tab on a textarea).
  return (
    <form
      ref={formRef}
      data-slot="chat-composer"
      data-state={open ? "open" : "rest"}
      className={cn(
        "@container flex w-full flex-col gap-1 rounded-[28px] border border-input bg-card p-1.5 shadow-sm transition-shadow focus-within:border-ring pointer-fine:focus-within:ring-3 pointer-fine:focus-within:ring-ring/30",
        className,
      )}
      onSubmit={handleSubmit}
      onFocus={handleFocus}
      onBlur={handleBlur}
    >
      <label htmlFor={id} className={showLabel ? "px-2 pt-1 text-xs font-medium text-muted-foreground" : "sr-only"}>
        {label}
      </label>
      {attachmentsSlot}
      <div
        data-testid="composer-grid"
        className={cn(
          "grid items-end gap-1 [grid-template-columns:1fr_auto] [grid-template-areas:'text_text'_'left_right']",
          !open &&
            "@min-[264px]:@max-[559px]:[grid-template-columns:auto_minmax(120px,1fr)_auto_auto] @min-[264px]:@max-[559px]:[grid-template-areas:'attach_text_voice_send']",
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
            // Centred on the 44 px buttons at rest: the box is 41 px (15 px root font), so the
            // row's bottom alignment alone left the text 1.5 px low (LUM-1047 fix pass 2).
            !open && "@min-[264px]:@max-[559px]:py-2.5 @min-[264px]:@max-[559px]:self-center",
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
        {/* Two rows: a flex box (attach, chip). One row at rest: `contents`, so the children are
            grid cells and use their own area names. An area class has no effect inside a flex box.
            At rest the chip is `sr-only`: out of the grid flow (absolutely positioned) but still
            in the tab order; focusing it opens the box. */}
        <div className={cn("flex min-w-0 items-center gap-1 [grid-area:left]", !open && "@min-[264px]:@max-[559px]:contents")}>
          {attachButton ? <div className="flex items-center [grid-area:attach]">{attachButton}</div> : null}
          {modelSlot ? (
            <div data-testid="composer-model" className={cn("min-w-0 [grid-area:chip]", !open && "@max-[559px]:sr-only")}>
              {modelSlot}
            </div>
          ) : null}
        </div>
        <div className={cn("flex items-center gap-1 [grid-area:right]", !open && "@min-[264px]:@max-[559px]:contents")}>
          {(voiceTranscribe || onTalk) && !streaming
            ? (() => {
                const dictation = voiceTranscribe ? (
                  <VoiceDictationButton
                    compact
                    transcribe={voiceTranscribe}
                    onTranscript={insertTranscript}
                    onBusyChange={setDictating}
                    disabled={disabled}
                    className={onTalk ? undefined : "[grid-area:voice]"}
                  />
                ) : null;
                if (!onTalk) return dictation;
                // One cell: Talk and Dictate share the voice slot, so the one-row phone layout
                // keeps its column count (LUM-1047). Talk hides while dictation records: one
                // owner of the microphone. On a narrow phone (under about 355 px) the row has
                // no room for it, so it shows only once the box is open.
                return (
                  <div className="flex items-center gap-1 [grid-area:voice]">
                    {!dictating ? (
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className={cn("rounded-full", !open && "@min-[264px]:@max-[311px]:hidden")}
                        onMouseDown={keepTextFocus}
                        onClick={onTalk}
                        disabled={disabled}
                        aria-label={TALK_ARIA_LABEL}
                        title={TALK_LABEL}
                        data-testid="composer-talk"
                      >
                        <AudioLines aria-hidden="true" />
                      </Button>
                    ) : null}
                    {dictation}
                  </div>
                );
              })()
            : null}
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
