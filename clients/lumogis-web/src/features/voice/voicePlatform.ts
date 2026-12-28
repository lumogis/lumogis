// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — per-platform settings of voice mode.
//
// Interrupting by SPEAKING needs the browser's echo cancellation to remove Lumogis's own
// voice from the microphone. Nothing short of a real device shows whether it does (Chromium's
// fake microphone has no echo), and the failure is Lumogis interrupting itself. So every
// platform starts on "tap" and a Chunk P proof promotes it here, one line each:
//   desktop (P-1), android (P-2), ios (P-3: WebKit bug 326286 crackle).

export type BargeIn = "speech" | "tap";
export type Platform = "desktop" | "android" | "ios";

export const BARGE_IN_BY_PLATFORM: Readonly<Record<Platform, BargeIn>> = {
  desktop: "tap",
  android: "tap",
  ios: "tap",
};

/**
 * WebKit bug 326286: on iOS 27.0 and 27.0.1 everything a page plays crackles while an
 * echo-cancelled microphone stream is open, muted or not. So the microphone is closed while
 * Lumogis thinks and speaks. Remove once iOS 27.0.x is rare.
 */
export const RELEASE_MIC_BY_PLATFORM: Readonly<Record<Platform, boolean>> = {
  desktop: false,
  android: false,
  ios: true,
};

/**
 * After Lumogis stops speaking the loop stays deaf this long: the room's tail must not be
 * heard as a question. Applies in both modes. Chunk P tunes it.
 */
export const HANDOVER_DEAF_MS = 600;

export function platformOf(ua: string, maxTouchPoints = 0): Platform {
  if (/iPhone|iPad|iPod/i.test(ua) || (/Macintosh/i.test(ua) && maxTouchPoints > 1)) return "ios";
  if (/Android/i.test(ua)) return "android";
  return "desktop";
}

export function bargeInMode(): BargeIn {
  if (typeof navigator === "undefined") return "tap";
  return BARGE_IN_BY_PLATFORM[platformOf(navigator.userAgent, navigator.maxTouchPoints)];
}

/** Never where speaking interrupts: that needs the microphone open while Lumogis speaks. */
export function releaseMicMode(): boolean {
  if (typeof navigator === "undefined" || bargeInMode() === "speech") return false;
  return RELEASE_MIC_BY_PLATFORM[platformOf(navigator.userAgent, navigator.maxTouchPoints)];
}
