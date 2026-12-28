// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1038 — the hide-until marker of the chat-screen line.
import { beforeEach, describe, expect, it, vi } from "vitest";

import { clearOnlineWeekSeen, hideOnlineLineUntil, onlineLineHiddenNow } from "../../../src/features/me/onlineWeekSeen";

const KEY = "lumogis:online-week-seen";

describe("onlineWeekSeen", () => {
  beforeEach(() => localStorage.clear());

  it("is hidden before the stored instant and shown after it", () => {
    hideOnlineLineUntil("2026-12-21T00:00:00.000Z");
    expect(onlineLineHiddenNow(Date.parse("2026-12-20T23:59:59Z"))).toBe(true);
    expect(onlineLineHiddenNow(Date.parse("2026-12-21T00:00:00Z"))).toBe(false);
    expect(onlineLineHiddenNow(Date.parse("2026-12-22T00:00:00Z"))).toBe(false);
  });

  it("reads nothing, garbage and blocked storage as not hidden", () => {
    expect(onlineLineHiddenNow()).toBe(false);
    localStorage.setItem(KEY, "not a date");
    expect(onlineLineHiddenNow()).toBe(false);
    const spy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(onlineLineHiddenNow()).toBe(false);
    spy.mockRestore();
  });

  it("clear removes the marker, and a blocked write does not throw", () => {
    hideOnlineLineUntil("2099-01-01T00:00:00.000Z");
    expect(onlineLineHiddenNow()).toBe(true);
    clearOnlineWeekSeen();
    expect(localStorage.getItem(KEY)).toBeNull();
    const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => hideOnlineLineUntil("2099-01-01T00:00:00.000Z")).not.toThrow();
    spy.mockRestore();
  });
});
