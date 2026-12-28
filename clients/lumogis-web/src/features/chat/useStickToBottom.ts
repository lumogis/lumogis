// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Keep a scroll region pinned to its newest content while the reader is at the
// bottom (LUM-1015). Scrolling away by hand (wheel up, a touch drag, PageUp / ArrowUp /
// Home, or dragging the scrollbar up) detaches; reaching the bottom again, or
// `jumpToLatest()` / `attach()`, re-attaches. Our own scrolls only move down, so
// they never detach. `atBottom === false` is the cue to show "Jump to latest".
// The scroll element is observed as well as the content (LUM-1047 fix pass), so a shrinking
// viewport (the phone keyboard, the tab bar stepping aside, the composer growing) re-pins while
// attached; a shrink only ever moves `scrollTop` down relative to the end, so it never detaches.
// A touch detaches only when one finger moves down TOUCH_DETACH_PX from where it started, i.e.
// drags toward older messages (LUM-1047 fix pass 2). Any touchmove used to detach, so a finger
// resting on the screen while an answer streamed left the view detached at the bottom and the
// suggestions that arrived next went out of view under "Jump to latest". A finger moving up
// (toward the end) or a pinch never detaches. `onScroll`'s upward-move rule stays the backstop
// for a scrollbar drag or a key: it detaches while a mouse or pen button is down on the region,
// and for HAND_INPUT_MS after that button is released or a key is pressed there. Any other
// upward move while attached is the browser clamping `scrollTop` after the content shrank for a
// moment (the streamed answer swapped for its saved row), and it re-pins instead: read as the
// reader's scroll, that clamp detached the view at the bottom about one time in three as the
// suggestions arrived (Playwright, LUM-1047 fix pass 2). Touch is not "input" here: the touch
// rule above already sees every touch scroll, and a resting finger must not turn a clamp into a
// detach. Known limit: a scroll with no pointer, key, wheel or touch (assistive-tech scrolling,
// an extension) re-pins while attached instead of detaching.
// `detach()` lets the page scroll to an older message (LUM-1049) without being pulled back.

import { useCallback, useEffect, useRef, useState, type RefObject } from "react";

/** How close to the bottom still counts as "at the bottom". */
export const STICK_THRESHOLD_PX = 80;

/** How far one finger must move down (toward older messages) before a touch detaches. */
export const TOUCH_DETACH_PX = 10;

/** How long after the reader's own input an upward scroll still counts as theirs. */
export const HAND_INPUT_MS = 1000;

const DETACH_KEYS = new Set(["PageUp", "ArrowUp", "Home"]);

function distanceFromBottom(el: HTMLElement): number {
  return el.scrollHeight - el.scrollTop - el.clientHeight;
}

export interface StickToBottom {
  atBottom: boolean;
  jumpToLatest(): void;
  attach(): void;
  /** Stop following the newest message, so the page can scroll to an older one (LUM-1049). */
  detach(): void;
}

export function useStickToBottom(
  scrollEl: RefObject<HTMLElement | null>,
  contentEl: RefObject<HTMLElement | null>,
): StickToBottom {
  const [atBottom, setAtBottom] = useState(true);
  const attached = useRef(true);
  const lastTop = useRef(0);

  const scrollToBottom = useCallback(() => {
    const el = scrollEl.current;
    if (el === null) return;
    el.scrollTop = el.scrollHeight;
    lastTop.current = el.scrollTop;
  }, [scrollEl]);

  const attach = useCallback(() => {
    attached.current = true;
    setAtBottom(true);
    scrollToBottom();
  }, [scrollToBottom]);

  const detachNow = useCallback(() => {
    attached.current = false;
    setAtBottom(false);
  }, []);

  useEffect(() => {
    const el = scrollEl.current;
    if (el === null) return undefined;
    lastTop.current = el.scrollTop;

    const detach = (): void => {
      attached.current = false;
      setAtBottom(false);
    };
    // When an upward scroll counts as the reader's (see the header): while a mouse or pen
    // button is down on the region, and until `handUntil` after it or a key.
    let buttonDown = false;
    let handUntil = 0;
    const handFor = (): void => {
      handUntil = performance.now() + HAND_INPUT_MS;
    };
    const onPointerDown = (e: PointerEvent): void => {
      if (e.pointerType !== "touch") buttonDown = true;
    };
    const onPointerUp = (): void => {
      if (!buttonDown) return;
      buttonDown = false;
      handFor();
    };
    const onWheel = (e: WheelEvent): void => {
      if (e.deltaY < 0) detach();
    };
    // `startY` is null when no single-finger touch is in progress.
    let startY: number | null = null;
    const onTouchStart = (e: TouchEvent): void => {
      startY = e.touches.length === 1 ? e.touches[0]!.clientY : null;
    };
    const onTouchMove = (e: TouchEvent): void => {
      if (startY === null || e.touches.length !== 1) return;
      if (e.touches[0]!.clientY - startY >= TOUCH_DETACH_PX) detach();
    };
    const onTouchEnd = (): void => {
      startY = null;
    };
    const onKeyDown = (e: KeyboardEvent): void => {
      handFor();
      if (DETACH_KEYS.has(e.key)) detach();
    };
    const onScroll = (): void => {
      const top = el.scrollTop;
      const moved = top - lastTop.current;
      lastTop.current = top;
      if (distanceFromBottom(el) <= STICK_THRESHOLD_PX) {
        attached.current = true;
        setAtBottom(true);
      } else if (moved < -1) {
        // Scrolled up. By hand (a scrollbar drag): detach. With no input from the reader it is
        // a clamp after the content shrank: our own scrolls only move down, so re-pin.
        if (attached.current && !buttonDown && performance.now() > handUntil) scrollToBottom();
        else detach();
      }
    };

    el.addEventListener("wheel", onWheel, { passive: true });
    el.addEventListener("touchstart", onTouchStart, { passive: true });
    el.addEventListener("touchmove", onTouchMove, { passive: true });
    el.addEventListener("touchend", onTouchEnd, { passive: true });
    el.addEventListener("touchcancel", onTouchEnd, { passive: true });
    el.addEventListener("keydown", onKeyDown);
    el.addEventListener("pointerdown", onPointerDown, { passive: true });
    // The button may be released outside the region.
    window.addEventListener("pointerup", onPointerUp, { passive: true });
    window.addEventListener("pointercancel", onPointerUp, { passive: true });
    el.addEventListener("scroll", onScroll, { passive: true });

    let observer: ResizeObserver | null = null;
    const content = contentEl.current;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(() => {
        if (attached.current) scrollToBottom();
      });
      if (content !== null) observer.observe(content);
      // The region itself shrinks when the keyboard opens. A future "question to the top on
      // send" (LUM-1035, Later) must stop this re-pin for that turn.
      observer.observe(el);
    }

    return () => {
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("touchstart", onTouchStart);
      el.removeEventListener("touchmove", onTouchMove);
      el.removeEventListener("touchend", onTouchEnd);
      el.removeEventListener("touchcancel", onTouchEnd);
      el.removeEventListener("keydown", onKeyDown);
      el.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("pointercancel", onPointerUp);
      el.removeEventListener("scroll", onScroll);
      observer?.disconnect();
    };
  }, [scrollEl, contentEl, scrollToBottom]);

  return { atBottom, jumpToLatest: attach, attach, detach: detachNow };
}
