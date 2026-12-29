// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The browser extension in a real Chromium: the page functions on small pages, and the built
// extension against an invented marketplace and a stand-in for Core, both on this machine.
// `npm run e2e:extension` builds both variants first. Nothing here reaches the internet: every
// host name is resolved to this machine. Set PLAYWRIGHT_CHROMIUM_PATH to use another Chromium.

import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests/extension-e2e",
  outputDir: "./test-results/extension",
  workers: 1,
  retries: 0,
  timeout: 90_000,
  reporter: [["list"]],
  use: { trace: "off" },
});
