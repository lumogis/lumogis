// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1041 — up to three suggested follow-up questions under the latest answer. A tap
// sends the text as the next question. The whole text is always visible (no line clamp,
// at most 100 characters), so what a tap sends is exactly what the member read. Not a
// live region: suggestions arrive quietly.

import { CornerDownRight } from "lucide-react";
import { useRef } from "react";

import { Button } from "../../components/ui/button";

export function FollowUps({
  items,
  onPick,
}: {
  items: string[];
  onPick(text: string, viaKeyboard: boolean): void;
}): JSX.Element | null {
  // A real Enter/Space press marks keyboard activation. `detail === 0` is not used:
  // some screen-reader activations (VoiceOver on iOS) also click with detail 0 and
  // would then open the phone keyboard.
  const keyRef = useRef(false);
  // 44 px in pixels, not `min-h-11`: that is rem-based and the app's root size is 15 px (41 px).
  if (items.length === 0) return null;
  return (
    <div role="group" aria-label="Suggested follow-ups" className="mt-2 flex flex-col gap-1">
      {items.map((text) => (
        <Button
          key={text}
          type="button"
          variant="ghost"
          className="h-auto min-h-[44px] w-full justify-start whitespace-normal text-left"
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") keyRef.current = true;
          }}
          // A key pressed but never released into a click must not mark the next tap.
          onBlur={() => {
            keyRef.current = false;
          }}
          onClick={() => {
            const viaKeyboard = keyRef.current;
            keyRef.current = false;
            onPick(text, viaKeyboard);
          }}
        >
          <CornerDownRight aria-hidden="true" className="shrink-0" />
          <span>{text}</span>
        </Button>
      ))}
    </div>
  );
}
