// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { describe, expect, it, vi } from "vitest";

import {
  BARGE_IN_BY_PLATFORM,
  RELEASE_MIC_BY_PLATFORM,
  platformOf,
  releaseMicMode,
} from "@/features/voice/voicePlatform";

describe("voicePlatform", () => {
  it("pins the table: tap everywhere until a Chunk P proof promotes a platform", () => {
    expect(BARGE_IN_BY_PLATFORM).toEqual({ desktop: "tap", android: "tap", ios: "tap" });
  });

  it("releases the microphone on iPhone and iPad only", () => {
    expect(RELEASE_MIC_BY_PLATFORM).toEqual({ desktop: false, android: false, ios: true });
    const ua = vi.spyOn(navigator, "userAgent", "get");
    const on = (value: string): boolean => {
      ua.mockReturnValue(value);
      return releaseMicMode();
    };
    expect(on("Mozilla/5.0 (iPhone; CPU iPhone OS 27_0 like Mac OS X) Safari/604")).toBe(true);
    expect(on("Mozilla/5.0 (iPad; CPU OS 27_0 like Mac OS X) Safari/604")).toBe(true);
    expect(on("Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/120 Mobile")).toBe(false);
    expect(on("Mozilla/5.0 (X11; Linux x86_64) Chrome/120")).toBe(false);
    ua.mockRestore();
  });

  it.each([
    ["Mozilla/5.0 (X11; Linux x86_64) Chrome/120", 0, "desktop"],
    ["Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/120 Mobile", 5, "android"],
    ["Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604", 5, "ios"],
    ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605", 5, "ios"],
    ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605", 0, "desktop"],
  ] as const)("reads %s as %s", (ua, touch, expected) => {
    expect(platformOf(ua, touch)).toBe(expected);
  });
});
