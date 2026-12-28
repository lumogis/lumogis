// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { act, renderHook } from "@testing-library/react";
import type { PointerEvent } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLongPress } from "../../src/hooks/useLongPress";

const ev = (pointerType: string, x = 0, y = 0, button = 0) =>
  ({ pointerType, clientX: x, clientY: y, button }) as unknown as PointerEvent;

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("useLongPress", () => {
  it("fires after 500 ms of a still touch", () => {
    const fn = vi.fn();
    const { result } = renderHook(() => useLongPress(fn));
    act(() => result.current.onPointerDown(ev("touch")));
    act(() => void vi.advanceTimersByTime(499));
    expect(fn).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(1));
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("does not fire on a mouse", () => {
    const fn = vi.fn();
    const { result } = renderHook(() => useLongPress(fn));
    act(() => result.current.onPointerDown(ev("mouse")));
    act(() => void vi.advanceTimersByTime(1000));
    expect(fn).not.toHaveBeenCalled();
  });

  it("fires on a mouse's primary button with { mouse: true }, never on another button (LUM-1047 fix pass 2)", () => {
    const fn = vi.fn();
    const { result } = renderHook(() => useLongPress(fn, { mouse: true }));
    act(() => result.current.onPointerDown(ev("mouse", 0, 0, 2)));
    act(() => void vi.advanceTimersByTime(1000));
    expect(fn).not.toHaveBeenCalled();
    act(() => result.current.onPointerDown(ev("mouse", 0, 0, 0)));
    act(() => void vi.advanceTimersByTime(500));
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("cancels on a move beyond 10 px", () => {
    const fn = vi.fn();
    const { result } = renderHook(() => useLongPress(fn));
    act(() => result.current.onPointerDown(ev("touch", 0, 0)));
    act(() => result.current.onPointerMove(ev("touch", 4, 4)));
    act(() => result.current.onPointerMove(ev("touch", 20, 0)));
    act(() => void vi.advanceTimersByTime(1000));
    expect(fn).not.toHaveBeenCalled();
  });

  it("cancels on pointerup and on pointercancel before 500 ms", () => {
    const fn = vi.fn();
    const { result } = renderHook(() => useLongPress(fn));
    act(() => result.current.onPointerDown(ev("touch")));
    act(() => result.current.onPointerUp(ev("touch")));
    act(() => void vi.advanceTimersByTime(1000));
    act(() => result.current.onPointerDown(ev("pen")));
    act(() => result.current.onPointerCancel(ev("pen")));
    act(() => void vi.advanceTimersByTime(1000));
    expect(fn).not.toHaveBeenCalled();
  });
});
