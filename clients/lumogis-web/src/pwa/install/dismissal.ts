// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — the iPhone "add to Home Screen" sheet: when it may appear. Device-local, kept on
// sign-out (a fact about this phone, no account data; ADR 242's per-member list is unchanged).
// Value: `{"snoozedUntil": <epoch ms>}` or the string `"never"`. Every storage call is in a
// try/catch: Safari private mode blocks storage, and then the sheet never shows (never nag).

import type { Platform } from "./platform";

export const INSTALL_SHEET_KEY = "lumogis:install-sheet";
export const SNOOZE_MS = 14 * 24 * 60 * 60 * 1000;

function defaultStorage(): Storage | null {
  try {
    return localStorage;
  } catch {
    return null;
  }
}

/** False when "never", while snoozed, or when storage throws; true on a missing or corrupt record. */
export function sheetAllowed(now: number = Date.now(), storage: Storage | null = defaultStorage()): boolean {
  let raw: string | null;
  try {
    if (!storage) return false;
    raw = storage.getItem(INSTALL_SHEET_KEY);
  } catch {
    return false;
  }
  if (raw === null) return true;
  if (raw === "never") return false;
  try {
    const until = (JSON.parse(raw) as { snoozedUntil?: unknown } | null)?.snoozedUntil;
    return typeof until === "number" ? now >= until : true;
  } catch {
    return true;
  }
}

export function snooze(now: number = Date.now(), storage: Storage | null = defaultStorage()): void {
  try {
    storage?.setItem(INSTALL_SHEET_KEY, JSON.stringify({ snoozedUntil: now + SNOOZE_MS }));
  } catch {
    /* storage blocked */
  }
}

export function never(storage: Storage | null = defaultStorage()): void {
  try {
    storage?.setItem(INSTALL_SHEET_KEY, "never");
  } catch {
    /* storage blocked */
  }
}

/** After the tour on an iPhone browser: not a sheet right after it. Never overwrites a record. */
export function snoozeAfterTour(
  platform: Platform,
  now: number = Date.now(),
  storage: Storage | null = defaultStorage(),
): void {
  if (platform.os !== "ios" || platform.standalone) return;
  try {
    if (!storage || storage.getItem(INSTALL_SHEET_KEY) !== null) return;
  } catch {
    return;
  }
  snooze(now, storage);
}
