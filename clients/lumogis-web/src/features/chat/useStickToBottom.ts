// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Keep a scroll region pinned to its newest content while the reader is at the
// bottom (LUM-1015). Scrolling away by hand (wheel up, touch, PageUp / ArrowUp /
// Home, or dragging the scrollbar up) detaches; reaching the bottom again, or
// `jumpToLatest()` / `attach()`, re-attaches. Our own scrolls only move down, so
// they never detach. `atBottom === false` is the cue to show "Jump to latest".

import { useCallback, useEffect, useRef, useState, type RefObject } from "react";

/** How close to the bottom still counts as "at the bottom". */
export const STICK_THRESHOLD_PX = 80;

const DETACH_KEYS = new Set(["PageUp", "ArrowUp", "Home"]);

function distanceFromBottom(el: HTMLElement): number {
  return el.scrollHeight - el.scrollTop - el.clientHeight;
}

export interface StickToBottom {
  atBottom: boolean;
  jumpToLatest(): void;
  attach(): void;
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

  useEffect(() => {
    const el = scrollEl.current;
    if (el === null) return undefined;
    lastTop.current = el.scrollTop;

    const detach = (): void => {
      attached.current = false;
      setAtBottom(false);
    };
    const onWheel = (e: WheelEvent): void => {
      if (e.deltaY < 0) detach();
    };
    const onTouchMove = (): void => detach();
    const onKeyDown = (e: KeyboardEvent): void => {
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
        // Scrolled up (scrollbar drag): content growth and our own scrolls only move down.
        detach();
      }
    };

    el.addEventListener("wheel", onWheel, { passive: true });
    el.addEventListener("touchmove", onTouchMove, { passive: true });
    el.addEventListener("keydown", onKeyDown);
    el.addEventListener("scroll", onScroll, { passive: true });

    let observer: ResizeObserver | null = null;
    const content = contentEl.current;
    if (content !== null && typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(() => {
        if (attached.current) scrollToBottom();
      });
      observer.observe(content);
    }

    return () => {
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("touchmove", onTouchMove);
      el.removeEventListener("keydown", onKeyDown);
      el.removeEventListener("scroll", onScroll);
      observer?.disconnect();
    };
  }, [scrollEl, contentEl, scrollToBottom]);

  return { atBottom, jumpToLatest: attach, attach };
}
