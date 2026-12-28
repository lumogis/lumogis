// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A long press on touch or pen (LUM-1047): fires once after `ms` (default 500) of a still
// press, and is cancelled by a move beyond `moveTolerancePx` (default 10), release, cancel or
// leave. A mouse triggers it only with `mouse: true`, and then only for the primary button
// (LUM-1047 fix pass 2: hold a suggested follow-up to edit it, "click and hold" on a desktop).
// iOS may turn a long press on selectable text into a text selection and send `pointercancel`,
// so a long press is a bonus on the iPhone and the tap toggle in ChatPage is the guaranteed path.

import { useCallback, useEffect, useRef, type PointerEvent } from "react";

export interface LongPressHandlers {
  onPointerDown(e: PointerEvent): void;
  onPointerUp(e: PointerEvent): void;
  onPointerCancel(e: PointerEvent): void;
  onPointerMove(e: PointerEvent): void;
  onPointerLeave(e: PointerEvent): void;
}

export function useLongPress(
  onLongPress: () => void,
  opts: { ms?: number; moveTolerancePx?: number; mouse?: boolean } = {},
): LongPressHandlers {
  const { ms = 500, moveTolerancePx = 10, mouse = false } = opts;
  const timer = useRef<number | null>(null);
  const origin = useRef<{ x: number; y: number } | null>(null);
  const callback = useRef(onLongPress);
  callback.current = onLongPress;

  const cancel = useCallback(() => {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
    origin.current = null;
  }, []);

  useEffect(() => cancel, [cancel]);

  const onPointerDown = useCallback(
    (e: PointerEvent) => {
      cancel();
      if (e.pointerType === "mouse" && (!mouse || e.button !== 0)) return;
      origin.current = { x: e.clientX, y: e.clientY };
      timer.current = window.setTimeout(() => {
        timer.current = null;
        origin.current = null;
        callback.current();
      }, ms);
    },
    [cancel, ms, mouse],
  );

  const onPointerMove = useCallback(
    (e: PointerEvent) => {
      const o = origin.current;
      if (o === null) return;
      if (Math.hypot(e.clientX - o.x, e.clientY - o.y) > moveTolerancePx) cancel();
    },
    [cancel, moveTolerancePx],
  );

  return {
    onPointerDown,
    onPointerUp: cancel,
    onPointerCancel: cancel,
    onPointerMove,
    onPointerLeave: cancel,
  };
}
