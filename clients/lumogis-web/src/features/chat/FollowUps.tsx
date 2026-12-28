// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1041 — up to three suggested follow-up questions under the latest answer. A tap
// sends the text as the next question. The whole text is always visible (no line clamp,
// at most 100 characters), so what a tap sends is exactly what the member read. Not a
// live region: suggestions arrive quietly.
//
// LUM-1047 fix pass 2 — a tap sends; press and hold puts the text in the box to edit. At 500 ms
// the hold ARMS (the button looks pressed and its icon becomes a pencil), so the member sees
// that letting go will edit, not send. Letting go commits while the button is still on screen:
// a touch on `touchend`, default prevented so no click is synthesised and nothing that slides
// under the finger is clicked; a mouse, or a pen with no touch events (a desktop pen), on the
// click that follows its release. A click after a touch commit is swallowed. Keyboard
// activation always sends. A pointercancel during the hold clears the cue but keeps the hold:
// iOS may cancel a long press, and an edit sends nothing. Sliding off an armed button does not
// cancel it (a press moved before 500 ms never arms).

import { CornerDownRight, Pencil } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "../../components/ui/button";
import { useLongPress } from "../../hooks/useLongPress";

type Pointer = "mouse" | "touch" | "pen";

export function FollowUps({
  items,
  onPick,
  onEdit,
}: {
  items: string[];
  onPick(text: string, viaKeyboard: boolean): void;
  /** A held suggestion: put it in the composer instead of sending it. */
  onEdit?(text: string, pointer: Pointer): void;
}): JSX.Element | null {
  if (items.length === 0) return null;
  return (
    <div role="group" aria-label="Suggested follow-ups" className="mt-2 flex flex-col gap-1">
      {items.map((text) => (
        <FollowUpItem key={text} text={text} onPick={onPick} onEdit={onEdit} />
      ))}
    </div>
  );
}

function FollowUpItem({
  text,
  onPick,
  onEdit,
}: {
  text: string;
  onPick(text: string, viaKeyboard: boolean): void;
  onEdit?(text: string, pointer: Pointer): void;
}): JSX.Element {
  // A real Enter/Space press marks keyboard activation. `detail === 0` is not used:
  // some screen-reader activations (VoiceOver on iOS) also click with detail 0 and
  // would then open the phone keyboard.
  const keyRef = useRef(false);
  // The hold fired for the current press; reset by the next pointerdown.
  const heldRef = useRef(false);
  // The hold was already committed on touchend (its click, if any, is swallowed).
  const committedRef = useRef(false);
  const pointerRef = useRef<Pointer>("mouse");
  const [armed, setArmed] = useState(false);
  const longPress = useLongPress(
    () => {
      if (onEdit === undefined) return;
      heldRef.current = true;
      setArmed(true);
    },
    { mouse: true },
  );
  const Icon = armed ? Pencil : CornerDownRight;
  // 44 px in pixels, not `min-h-11`: that is rem-based and the app's root size is 15 px (41 px).
  return (
    <Button
      type="button"
      variant="ghost"
      data-armed={armed ? "true" : undefined}
      className="h-auto min-h-[44px] w-full justify-start whitespace-normal text-left data-[armed=true]:bg-muted"
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") keyRef.current = true;
      }}
      // A key pressed but never released into a click must not mark the next tap.
      onBlur={() => {
        keyRef.current = false;
      }}
      onPointerDown={(e) => {
        heldRef.current = false;
        committedRef.current = false;
        setArmed(false);
        pointerRef.current = e.pointerType === "touch" || e.pointerType === "pen" ? e.pointerType : "mouse";
        longPress.onPointerDown(e);
      }}
      onPointerUp={longPress.onPointerUp}
      onPointerMove={longPress.onPointerMove}
      onPointerCancel={(e) => {
        longPress.onPointerCancel(e);
        setArmed(false);
      }}
      onPointerLeave={(e) => {
        longPress.onPointerLeave(e);
        setArmed(false);
      }}
      onTouchEnd={(e) => {
        if (!heldRef.current || committedRef.current || pointerRef.current === "mouse") return;
        // No synthesised click: iOS would otherwise click whatever slides under the finger.
        e.preventDefault();
        committedRef.current = true;
        onEdit?.(text, pointerRef.current);
      }}
      onContextMenu={(e) => {
        // A long press on a phone opens the context menu; a desktop right-click keeps it.
        if (pointerRef.current !== "mouse") e.preventDefault();
      }}
      onClick={() => {
        const viaKeyboard = keyRef.current;
        keyRef.current = false;
        const held = heldRef.current;
        const committed = committedRef.current;
        heldRef.current = false;
        committedRef.current = false;
        setArmed(false);
        if (held && !viaKeyboard) {
          // A mouse or desktop pen commits on its own click; a touch already did on touchend.
          if (!committed) onEdit?.(text, pointerRef.current);
          return;
        }
        onPick(text, viaKeyboard);
      }}
    >
      <Icon aria-hidden="true" className="shrink-0" />
      <span>{text}</span>
    </Button>
  );
}
