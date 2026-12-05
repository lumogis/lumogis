// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1047 (P2) — pages that render OUTSIDE the app shell (sign-in, setup, invite, forgot
// password) must keep scrolling the document on a short phone screen. The shell is
// `position: fixed`, so nothing may put `overflow: hidden` on html or body.
//
// No sign-in needed. Asserts layout facts in Chromium emulation; real-phone feel is the
// maintainer's manual proof on an iPhone.

import { test, expect } from "@playwright/test";

test.describe("pre-auth pages on a short phone screen", () => {
  test.use({ viewport: { width: 390, height: 500 }, hasTouch: true });

  test("/forgot-password renders outside the shell, scrolls, and its text box is 16 px", async ({ page }) => {
    await page.goto("/forgot-password");
    await expect(page.getByRole("heading").first()).toBeVisible({ timeout: 20_000 });
    await expect(page.locator(".lumogis-shell")).toHaveCount(0);

    const overflow = await page.evaluate(() => ({
      body: getComputedStyle(document.body).overflowY,
      html: getComputedStyle(document.documentElement).overflowY,
    }));
    expect(overflow.body).not.toBe("hidden");
    expect(overflow.html).not.toBe("hidden");

    // The page must be taller than the screen, or "it scrolls" would pass vacuously.
    await page.setViewportSize({ width: 390, height: 360 });
    const tall = await page.evaluate(() => (document.scrollingElement?.scrollHeight ?? 0) > innerHeight);
    expect(tall, "the page fits the screen, so scrolling it proves nothing").toBe(true);
    await page.evaluate(() => window.scrollTo(0, 200));
    expect(await page.evaluate(() => scrollY)).toBeGreaterThan(0);

    const box = page.getByRole("textbox").first();
    if (await box.count()) {
      expect(await box.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThanOrEqual(16);
    }
  });
});
