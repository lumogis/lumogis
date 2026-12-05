// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — "Suggest follow-up questions" (LUM-1041), a per-browser choice that is ON
// by default. The key holds "1" when it is off.

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getFollowUpsShown, setFollowUpsShown, useFollowUpsShown } from "../../src/design/followUpsShown";

const KEY = "lumogis-followups-hidden";

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe("followUpsShown (LUM-1041)", () => {
  it("is on by default", () => {
    expect(getFollowUpsShown()).toBe(true);
  });

  it("set(false) stores '1' and fires the change event; set(true) removes the key", () => {
    const seen: boolean[] = [];
    const on = (e: Event) => seen.push((e as CustomEvent<boolean>).detail);
    window.addEventListener("lumogis:followups-shown", on);
    setFollowUpsShown(false);
    expect(localStorage.getItem(KEY)).toBe("1");
    expect(getFollowUpsShown()).toBe(false);
    setFollowUpsShown(true);
    expect(localStorage.getItem(KEY)).toBeNull();
    expect(getFollowUpsShown()).toBe(true);
    window.removeEventListener("lumogis:followups-shown", on);
    expect(seen).toEqual([false, true]);
  });

  it("reads as shown when storage throws (private mode)", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(getFollowUpsShown()).toBe(true);
  });

  it("does not throw when storage refuses the write", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => setFollowUpsShown(false)).not.toThrow();
  });

  it("the hook follows set() and another tab's storage event", () => {
    const { result } = renderHook(() => useFollowUpsShown());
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

  it("a second hook instance in the same tab follows set()", () => {
    const a = renderHook(() => useFollowUpsShown());
    const b = renderHook(() => useFollowUpsShown());
    act(() => a.result.current[1](false));
    expect(b.result.current[0]).toBe(false);
  });
});
