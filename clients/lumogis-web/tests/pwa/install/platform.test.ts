// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — device and browser detection.

import { afterEach, describe, expect, it, vi } from "vitest";

import { detectPlatform, phoneSurfacesUseful, readPlatformEnv } from "../../../src/pwa/install/platform";

const IPHONE_SAFARI =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";
const IPHONE_CHROME =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1";
const IPHONE_EDGE =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) EdgiOS/131.0.2903.66 Version/18.0 Mobile/15E148 Safari/605.1.15";
const IPHONE_FIREFOX =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) FxiOS/133.0 Mobile/15E148 Safari/605.1.15";
const MAC_SAFARI =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15";
const ANDROID_CHROME =
  "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36";
const ANDROID_SAMSUNG =
  "Mozilla/5.0 (Linux; Android 14; SM-S911B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/26.0 Chrome/122.0.0.0 Mobile Safari/537.36";
const WIN_CHROME =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const WIN_EDGE = `${WIN_CHROME} Edg/131.0.0.0`;

describe("detectPlatform", () => {
  it.each([
    ["iPhone Safari", IPHONE_SAFARI, 5, false, "ios", "safari", false],
    ["iPhone Chrome", IPHONE_CHROME, 5, false, "ios", "chrome", false],
    ["iPhone Edge", IPHONE_EDGE, 5, false, "ios", "edge", false],
    ["iPhone Firefox", IPHONE_FIREFOX, 5, false, "ios", "firefox", false],
    ["iPadOS in desktop mode", MAC_SAFARI, 5, false, "ios", "safari", false],
    ["macOS Safari", MAC_SAFARI, 0, false, "desktop", "safari", false],
    ["Android Chrome", ANDROID_CHROME, 5, false, "android", "chrome", false],
    ["Android Samsung Internet", ANDROID_SAMSUNG, 5, false, "android", "samsung", false],
    ["Windows Chrome", WIN_CHROME, 0, false, "desktop", "chrome", false],
    ["Windows Edge", WIN_EDGE, 0, false, "desktop", "edge", false],
    ["iPhone Safari installed", IPHONE_SAFARI, 5, true, "ios", "safari", true],
  ])("%s", (_name, userAgent, maxTouchPoints, standalone, os, browser, expectStandalone) => {
    expect(detectPlatform({ userAgent, maxTouchPoints, standalone })).toEqual({
      os,
      browser,
      standalone: expectStandalone,
    });
  });

  it("an unknown mobile UA is os 'other'", () => {
    expect(detectPlatform({ userAgent: "SomeBrowser/1.0 Mobi", maxTouchPoints: 5, standalone: false }).os).toBe("other");
  });
});

describe("phoneSurfacesUseful (R1)", () => {
  it("an installed desktop app still wants the phone code; an installed phone app does not", () => {
    expect(phoneSurfacesUseful({ os: "desktop", browser: "chrome", standalone: true })).toBe(true);
    expect(phoneSurfacesUseful({ os: "ios", browser: "safari", standalone: true })).toBe(false);
    expect(phoneSurfacesUseful({ os: "android", browser: "chrome", standalone: false })).toBe(true);
  });
});

describe("readPlatformEnv", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    Reflect.deleteProperty(navigator, "standalone");
  });

  it("without matchMedia it does not throw; standalone comes from navigator.standalone only", () => {
    vi.stubGlobal("matchMedia", undefined);
    expect(typeof window.matchMedia).not.toBe("function");
    expect(readPlatformEnv().standalone).toBe(false);
    Object.defineProperty(navigator, "standalone", { value: true, configurable: true });
    expect(readPlatformEnv().standalone).toBe(true);
  });

  it("reads display-mode: standalone when matchMedia exists", () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q === "(display-mode: standalone)" }));
    expect(readPlatformEnv().standalone).toBe(true);
  });
});
