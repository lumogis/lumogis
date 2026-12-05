// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — how the start-up model download RENDERS, in a real browser at 1280 and 390.
//
// `GET /api/v1/setup/status` is fixed with `page.route`. This proves the client shows what
// Core says it should (the setup card, the shell banner, the chat empty-region line, and that
// the notice goes away when the block turns `ready`). It does NOT prove the figures, the time
// left or when Core says "ready": those are computed in Core (orchestrator
// test_ollama_model_install.py) and a fixture cannot test them (the vacuous-test principle).
//
// The overflow measure is the `document.body` form on purpose (see forgot_password.spec.ts).

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const DOWNLOADING = {
  state: "downloading",
  seconds_left: 410,
  reason: null,
  items: [
    { role: "search", state: "ready", bytes_done: 274_302_012, bytes_total: 274_302_012 },
    { role: "chat", state: "downloading", bytes_done: 801_000_000, bytes_total: 2_019_393_189 },
  ],
};
const READY = {
  state: "ready",
  seconds_left: null,
  reason: null,
  items: [
    { role: "search", state: "ready", bytes_done: null, bytes_total: null },
    { role: "chat", state: "ready", bytes_done: null, bytes_total: null },
  ],
};

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

/** Answer the status route from `box.models` until a test changes it. */
async function routeStatus(
  page: Page,
  box: { needsSetup: boolean; models: unknown },
): Promise<void> {
  await page.route(
    (url) => url.pathname === "/api/v1/setup/status",
    (route) =>
      route.fulfill({
        json: { needs_setup: box.needsSetup, models: box.models },
        headers: { "Cache-Control": "no-store" },
      }),
  );
}

async function overflowPx(page: Page): Promise<number> {
  return page.evaluate(() => document.body.scrollWidth - window.innerWidth);
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1009 model download renders (${vp.label})`, () => {
    test.use({ viewport: vp.size });

    test("setup page: the card shows the download and goes away when it is ready", async ({ page }) => {
      // The status says setup is needed, so the app shows the setup page even on a claimed stack.
      const box = { needsSetup: true, models: DOWNLOADING as unknown };
      await routeStatus(page, box);
      await page.goto("/setup");
      await expect(page.getByRole("heading", { name: "Create the admin account" })).toBeVisible({
        timeout: 30_000,
      });
      const card = page.getByTestId("model-download-card");
      await expect(card).toBeVisible();
      await expect(card.getByText("Lumogis is downloading its AI models")).toBeVisible();
      await expect(card.getByText(/You can create the account now/)).toBeVisible();
      await expect(card.getByRole("progressbar", { name: "Model download" })).toBeVisible();
      expect(await overflowPx(page)).toBeLessThanOrEqual(0);

      box.models = READY;
      await expect(page.getByTestId("model-download-card")).toHaveCount(0, { timeout: 15_000 });
    });

    test("signed in: the shell banner and the empty chat line, then gone when ready", async ({ page }) => {
      test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
      const box = { needsSetup: false, models: DOWNLOADING as unknown };
      await routeStatus(page, box);
      await page.route(
        (url) => url.pathname === "/api/v1/conversations",
        (route) =>
          route.request().method() === "GET"
            ? route.fulfill({ json: { conversations: [] } })
            : route.continue(),
      );
      await loginWithSmokeCredentials(page);
      await page.goto("/chat");
      await expect(page.getByTestId("model-download-banner")).toBeVisible({ timeout: 30_000 });
      await expect(page.getByText("Chat will be ready in about 7 minutes.").first()).toBeVisible();
      await expect(page.getByTestId("model-download-line")).toBeVisible();
      expect(await overflowPx(page)).toBeLessThanOrEqual(0);

      box.models = READY;
      await expect(page.getByTestId("model-download-banner")).toHaveCount(0, { timeout: 15_000 });
      await expect(page.getByTestId("model-download-line")).toHaveCount(0);
    });
  });
}
