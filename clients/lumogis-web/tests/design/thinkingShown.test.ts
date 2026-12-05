// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — "Show the model's thinking" (LUM-1013), a per-browser choice that is ON by
// default. The key holds "1" when the thinking is hidden. W5.

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getThinkingShown, setThinkingShown, useThinkingShown } from "../../src/design/thinkingShown";

const KEY = "lumogis-thinking-hidden";

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe("thinkingShown (W5)", () => {
  it("is on by default", () => {
    expect(getThinkingShown()).toBe(true);
  });

  it("set(false) stores '1' and fires the change event; set(true) removes the key", () => {
    const seen: boolean[] = [];
    const on = (e: Event) => seen.push((e as CustomEvent<boolean>).detail);
    window.addEventListener("lumogis:thinking-shown", on);
    setThinkingShown(false);
    expect(localStorage.getItem(KEY)).toBe("1");
    expect(getThinkingShown()).toBe(false);
    setThinkingShown(true);
    expect(localStorage.getItem(KEY)).toBeNull();
    expect(getThinkingShown()).toBe(true);
    window.removeEventListener("lumogis:thinking-shown", on);
    expect(seen).toEqual([false, true]);
  });

  it("reads as shown when storage throws (private mode)", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(getThinkingShown()).toBe(true);
  });

  it("does not throw when storage refuses the write", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => setThinkingShown(false)).not.toThrow();
  });

  it("the hook follows set() and another tab's storage event", () => {
    const { result } = renderHook(() => useThinkingShown());
    expect(result.current[0]).toBe(true);
    act(() => result.current[1](false));
    expect(result.current[0]).toBe(false);
    expect(localStorage.getItem(KEY)).toBe("1");
    // Another tab turns it back on.
    act(() => {
      localStorage.removeItem(KEY);
      window.dispatchEvent(new StorageEvent("storage", { key: KEY }));
    });
    expect(result.current[0]).toBe(true);
  });
});
