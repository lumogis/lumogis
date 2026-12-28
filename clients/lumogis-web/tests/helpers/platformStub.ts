// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Pretend to be a phone or a desktop, in a tab or as an installed app. Undone by
// `vi.restoreAllMocks()` plus `restorePlatform()`.

import { vi } from "vitest";

const USER_AGENTS = {
  iphone:
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148",
  android: "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Mobile Safari/537.36",
  desktop: "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
};

export function stubPlatform(device: keyof typeof USER_AGENTS, opts: { standalone: boolean }): void {
  vi.spyOn(navigator, "userAgent", "get").mockReturnValue(USER_AGENTS[device]);
  Object.defineProperty(navigator, "standalone", { value: opts.standalone, configurable: true });
}

export function restorePlatform(): void {
  Reflect.deleteProperty(navigator, "standalone");
}
