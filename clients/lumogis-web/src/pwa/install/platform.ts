// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — what kind of device and browser is this, and is Lumogis already running as an
// installed app? Pure: classify once, from injectable inputs.

export type InstallOs = "ios" | "android" | "desktop" | "other";
export type InstallBrowser = "safari" | "chrome" | "edge" | "firefox" | "samsung" | "other";

export interface Platform {
  os: InstallOs;
  browser: InstallBrowser;
  standalone: boolean;
}

export interface PlatformEnv {
  userAgent: string;
  maxTouchPoints: number;
  standalone: boolean;
}

/** Read the live environment. `matchMedia` is guarded because not every environment has it (as `design/theme.ts` does). */
export function readPlatformEnv(): PlatformEnv {
  const nav = navigator as Navigator & { standalone?: boolean };
  const displayStandalone =
    typeof window.matchMedia === "function" && window.matchMedia("(display-mode: standalone)").matches;
  return {
    userAgent: nav.userAgent ?? "",
    maxTouchPoints: nav.maxTouchPoints ?? 0,
    standalone: displayStandalone || nav.standalone === true,
  };
}

function iosBrowser(ua: string): InstallBrowser {
  if (/CriOS/.test(ua)) return "chrome";
  if (/EdgiOS/.test(ua)) return "edge";
  if (/FxiOS/.test(ua)) return "firefox";
  if (/Safari/.test(ua) && !/OPiOS|GSA|DuckDuckGo/.test(ua)) return "safari";
  return "other";
}

function androidBrowser(ua: string): InstallBrowser {
  if (/SamsungBrowser/.test(ua)) return "samsung";
  if (/EdgA/.test(ua)) return "edge";
  if (/Firefox/.test(ua)) return "firefox";
  if (/Chrome/.test(ua)) return "chrome";
  return "other";
}

function desktopBrowser(ua: string): InstallBrowser {
  if (/Edg\//.test(ua)) return "edge";
  if (/Firefox/.test(ua)) return "firefox";
  if (/Chrome|Chromium/.test(ua)) return "chrome";
  if (/Safari/.test(ua)) return "safari";
  return "other";
}

export function detectPlatform(env: PlatformEnv = readPlatformEnv()): Platform {
  const ua = env.userAgent;
  const { standalone } = env;
  // iPadOS 13+ asks for the desktop site and reports as a Mac; only touch tells them apart.
  if (/iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && env.maxTouchPoints > 1)) {
    return { os: "ios", browser: iosBrowser(ua), standalone };
  }
  if (/Android/.test(ua)) return { os: "android", browser: androidBrowser(ua), standalone };
  if (/Mobi/.test(ua)) return { os: "other", browser: "other", standalone };
  return { os: "desktop", browser: desktopBrowser(ua), standalone };
}

/**
 * Whether "put Lumogis on your phone" is worth showing. An installed phone app is already on
 * the phone; an installed DESKTOP app still wants the code for the household's phones (R1).
 */
export function phoneSurfacesUseful(p: Platform): boolean {
  return !(p.standalone && p.os !== "desktop");
}
