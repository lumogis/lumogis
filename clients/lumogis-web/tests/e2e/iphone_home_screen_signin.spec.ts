// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1215 — the iPhone Home Screen app's own sign-in and "Keep me signed in", against a real Core.
//
// Why live: the fault needs Core's refresh rotation and reuse detection behind two browser
// contexts that start with the same cookie, which is what iOS does when the app is added.
// Chromium with an iPhone user agent and `navigator.standalone` stands in for the app; iOS
// itself is not covered here.
//
// Needs a running stack and LUMOGIS_WEB_SMOKE_*; skipped without them. No route mocks.

import { expect, test, type BrowserContext, type Page } from "@playwright/test";

import { hasSmokeCreds, smokeCredsSkipMessage, smokeEmail, smokePassword } from "./smoke-auth";

const IPHONE_UA =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148";

async function signIn(page: Page, keep = true): Promise<void> {
  await expect(page.getByLabel("Email")).toBeVisible();
  await page.getByLabel("Email").fill(smokeEmail);
  const password = page.getByLabel("Password", { exact: true });
  await password.fill(smokePassword);
  if (!keep) await page.getByText("Keep me signed in").click();
  await password.press("Enter");
  await expectSignedIn(page);
}

async function expectSignedIn(page: Page): Promise<void> {
  await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
}

async function reloadSignedIn(page: Page): Promise<void> {
  await page.reload();
  await expectSignedIn(page);
}

test.describe("iPhone Home Screen app sign-in (LUM-1215)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("an app holding the browser's cookie asks once, and both stay signed in", async ({ browser }) => {
    const tab: BrowserContext = await browser.newContext();
    const app: BrowserContext = await browser.newContext({ userAgent: IPHONE_UA });
    await app.addInitScript(() => {
      Object.defineProperty(navigator, "standalone", { value: true, configurable: true });
    });
    try {
      const a = await tab.newPage();
      await a.goto("/");
      await signIn(a);
      // Adding to the Home Screen: iOS copies the cookies, once.
      await app.addCookies(await tab.cookies());

      const b = await app.newPage();
      await b.goto("/");
      await signIn(b);

      await reloadSignedIn(a);
      await reloadSignedIn(b);
      await reloadSignedIn(a);
      await reloadSignedIn(b);
    } finally {
      await tab.close();
      await app.close();
    }
  });

  test("an unticked sign-in sets a cookie that ends with the browser", async ({ page, context }) => {
    const refreshCookie = async () => (await context.cookies()).find((c) => c.name === "lumogis_refresh");
    await page.goto("/");
    await signIn(page, false);
    expect((await refreshCookie())?.expires).toBe(-1);
    await reloadSignedIn(page);
    expect((await refreshCookie())?.expires).toBe(-1);
  });
});
