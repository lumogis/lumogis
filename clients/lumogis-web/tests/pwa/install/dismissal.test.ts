// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — when the iPhone sheet may show.

import { describe, expect, it } from "vitest";

import {
  INSTALL_SHEET_KEY,
  SNOOZE_MS,
  never,
  sheetAllowed,
  snooze,
  snoozeAfterTour,
} from "../../../src/pwa/install/dismissal";

function fakeStorage(initial: Record<string, string> = {}): Storage {
  const m = new Map(Object.entries(initial));
  return {
    getItem: (k: string) => (m.has(k) ? (m.get(k) as string) : null),
    setItem: (k: string, v: string) => void m.set(k, v),
    removeItem: (k: string) => void m.delete(k),
    clear: () => m.clear(),
    key: () => null,
    get length() {
      return m.size;
    },
  } as Storage;
}

const throwing = {
  getItem() {
    throw new Error("blocked");
  },
  setItem() {
    throw new Error("blocked");
  },
} as unknown as Storage;

const NOW = 1_800_000_000_000;
const IOS = { os: "ios", browser: "safari", standalone: false } as const;

describe("dismissal", () => {
  it("allowed when empty; snooze blocks for exactly 14 days", () => {
    const s = fakeStorage();
    expect(sheetAllowed(NOW, s)).toBe(true);
    snooze(NOW, s);
    expect(sheetAllowed(NOW + SNOOZE_MS - 1, s)).toBe(false);
    expect(sheetAllowed(NOW + SNOOZE_MS, s)).toBe(true);
  });

  it("never() blocks forever", () => {
    const s = fakeStorage();
    never(s);
    expect(sheetAllowed(NOW + 100 * SNOOZE_MS, s)).toBe(false);
  });

  it("a corrupt record reads as allowed", () => {
    expect(sheetAllowed(NOW, fakeStorage({ [INSTALL_SHEET_KEY]: "{oops" }))).toBe(true);
  });

  it("blocked storage: never allowed (never nag), and writing does not throw", () => {
    expect(sheetAllowed(NOW, throwing)).toBe(false);
    expect(() => snooze(NOW, throwing)).not.toThrow();
    expect(() => never(throwing)).not.toThrow();
  });

  it("snoozeAfterTour: an iPhone browser with no record gets a 14-day snooze", () => {
    const s = fakeStorage();
    snoozeAfterTour(IOS, NOW, s);
    expect(JSON.parse(s.getItem(INSTALL_SHEET_KEY) as string)).toEqual({ snoozedUntil: NOW + SNOOZE_MS });
  });

  it("snoozeAfterTour leaves an existing record, a desktop and an installed iPhone alone", () => {
    const withNever = fakeStorage({ [INSTALL_SHEET_KEY]: "never" });
    snoozeAfterTour(IOS, NOW, withNever);
    expect(withNever.getItem(INSTALL_SHEET_KEY)).toBe("never");
    const desktop = fakeStorage();
    snoozeAfterTour({ os: "desktop", browser: "chrome", standalone: false }, NOW, desktop);
    expect(desktop.getItem(INSTALL_SHEET_KEY)).toBeNull();
    const installed = fakeStorage();
    snoozeAfterTour({ ...IOS, standalone: true }, NOW, installed);
    expect(installed.getItem(INSTALL_SHEET_KEY)).toBeNull();
  });
});
