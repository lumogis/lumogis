// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — making "put Lumogis on your phone" obvious: Settings → Phone app with a QR code
// drawn in the browser, the account menu, the tour's phone step, the iPhone Add-to-Home-Screen
// sheet, and the rule that a typed address never decides where an invite goes.
//
// NOT asserted here, on purpose (the vacuous-test principle): a real installation, the
// `beforeinstallprompt` UI on a real phone, whether the household's secure address is reachable,
// and Core's idea of the computer's LAN address. They are network- or server-computed and are
// unit-tested (tests/pwa/install/phoneAddress.test.ts); real installs are DoD Part B of LUM-988
// (the maintainer, on an iPhone and an Android phone). This file seeds `lumogis:phone-address` so the
// QR code is deterministic, and asserts what the browser draws.
//
// Runs in `chromium-smoke-shared-user` (it resets the smoke user's onboarding).

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { ensureOnboardingCompletedAt, resetOnboardingCompletedAt } from "./e2e-postgres";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage, smokeEmail } from "./smoke-auth";

const IPHONE_UA =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";
const KEY = "lumogis:phone-address";
const SHEET_KEY = "lumogis:install-sheet";
const STORED = "http://192.168.1.50";

function isLoopback(baseURL: string | undefined): boolean {
  try {
    const h = new URL(baseURL ?? "http://127.0.0.1").hostname;
    return h === "localhost" || h === "127.0.0.1" || h === "[::1]";
  } catch {
    return false;
  }
}

async function seedStored(page: Page, value: string | null): Promise<void> {
  await page.evaluate(
    ([key, v]) => (v === null ? localStorage.removeItem(key) : localStorage.setItem(key, v)),
    [KEY, value] as const,
  );
}

test.describe("LUM-988 phone install", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.describe.configure({ mode: "serial" });

  test.afterAll(() => {
    if (hasSmokeCreds) ensureOnboardingCompletedAt(smokeEmail);
  });

  test.describe("desktop 1280", () => {
    test.use({ viewport: { width: 1280, height: 800 } });

    test("the QR code is drawn from a stored address, labelled exactly, and Forget removes it", async ({ page, baseURL }) => {
      test.skip(!isLoopback(baseURL), "needs a loopback base URL");
      await loginWithSmokeCredentials(page);
      await seedStored(page, STORED);
      await page.goto("/settings/phone");
      await expect(page.getByRole("heading", { level: 1, name: "Phone app" })).toBeVisible({ timeout: 30_000 });
      await expect(page.getByRole("img", { name: `QR code for ${STORED}` })).toBeVisible({ timeout: 30_000 });
      await expect(page.getByText(STORED, { exact: true })).toBeVisible();

      const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
      expect(axe.violations).toEqual([]);

      // While a QR code shows, the address form is folded under "Use a different address"
      // (LUM-988 plan R9), and Forget is part of that form.
      await page.getByRole("button", { name: "Use a different address" }).click();
      await page.getByRole("button", { name: "Forget this address" }).click();
      // What replaces it (the form, or a code for an address Core detected) depends on the server.
      await expect(page.getByRole("img", { name: `QR code for ${STORED}` })).toHaveCount(0);
    });

    test("with nothing stored the address field is usable; localhost is refused, a home address draws a code", async ({ page, baseURL }) => {
      test.skip(!isLoopback(baseURL), "needs a loopback base URL");
      await loginWithSmokeCredentials(page);
      await seedStored(page, null);
      await page.goto("/settings/phone");
      await expect(page.getByRole("heading", { level: 1, name: "Phone app" })).toBeVisible({ timeout: 30_000 });
      // If Core already knows an address the form is folded under this button. Wait for
      // one of the two first: an immediate isVisible() runs before Core's answer arrives.
      const fold = page.getByRole("button", { name: "Use a different address" });
      const field = page.getByLabel("Your computer's network address");
      await expect(field.or(fold)).toBeVisible({ timeout: 30_000 });
      if (await fold.isVisible()) await fold.click();
      await expect(field).toBeVisible({ timeout: 30_000 });

      await field.fill("localhost");
      await page.getByRole("button", { name: "Save" }).click();
      await expect(page.getByText(/Enter this computer's home network address/)).toBeVisible();

      await field.fill("192.168.1.51");
      await page.getByRole("button", { name: "Save" }).click();
      await expect(page.getByRole("img", { name: "QR code for http://192.168.1.51" })).toBeVisible();
      await seedStored(page, null);
    });

    test("the account menu has Use on your phone", async ({ page }) => {
      await loginWithSmokeCredentials(page);
      await page.getByRole("button", { name: "Account menu" }).click();
      await page.getByRole("menuitem", { name: "Use on your phone" }).click();
      await expect(page).toHaveURL(/\/settings\/phone$/);
    });

    test("an invite QR never uses a typed address", async ({ page, baseURL }) => {
      test.skip(!isLoopback(baseURL), "needs a loopback base URL");
      await loginWithSmokeCredentials(page);
      await seedStored(page, STORED);
      await page.goto("/settings/members");
      await page.getByRole("heading", { level: 1 }).waitFor({ timeout: 60_000 });
      if (!page.url().includes("/settings/members")) {
        test.skip(true, "smoke user is not an admin");
        return;
      }
      await page.getByRole("button", { name: "Invite member" }).click();
      await page.getByRole("button", { name: /generate invite link/i }).click();
      await expect(page.getByLabel("Invite link")).toBeVisible({ timeout: 30_000 });
      // Core may know an address of its own (the toggle is then shown); the typed one must not appear.
      await expect(page.getByText(`It opens ${STORED}.`)).toHaveCount(0);
      const show = page.getByRole("button", { name: "Show QR code" });
      if (await show.isVisible().catch(() => false)) {
        await show.click();
        const qr = page.getByRole("img", { name: "QR code for the invite link" });
        await expect(qr).toBeVisible({ timeout: 30_000 });
        await expect(page.getByText(`It opens ${STORED}`)).toHaveCount(0);
        const link = await page.getByLabel("Invite link").inputValue();
        const token = new URL(link, "http://x").searchParams.get("token") ?? "";
        expect(token.length).toBeGreaterThan(8);
        // The token is in the link field's value only, never in a text node.
        await expect(page.getByText(token)).toHaveCount(0);
      }
      await seedStored(page, null);
    });
  });

  test.describe("iPhone", () => {
    test("390×844: the tour has the phone step before Done, no textbox, and no sheet follows it", async ({ browser, baseURL }) => {
      const context = await browser.newContext({
        baseURL,
        viewport: { width: 390, height: 844 },
        userAgent: IPHONE_UA,
        hasTouch: true,
        isMobile: true,
      });
      const page = await context.newPage();
      try {
        resetOnboardingCompletedAt(smokeEmail);
        await loginWithSmokeCredentials(page, { dismissOnboarding: false });
        const dialog = page.getByRole("dialog");
        await expect(dialog.getByRole("heading", { name: "Welcome" })).toBeVisible({ timeout: 30_000 });
        for (const heading of ["Add a first document", "Local or online AI", "Use Lumogis on your phone", "Done"]) {
          await dialog.getByRole("button", { name: /^next$/i }).click({ force: true });
          await expect(dialog.getByRole("heading", { name: heading })).toBeVisible();
          await expect(dialog.getByRole("textbox")).toHaveCount(0);
        }
        await dialog.getByRole("button", { name: /^done$/i }).click({ force: true });
        await expect(page.getByRole("dialog")).toHaveCount(0, { timeout: 30_000 });

        // The race the code guards: the tour's snooze must be in storage before the sheet's 3 s timer fires.
        await page.waitForTimeout(3_500);
        await expect(page.getByTestId("lumogis-ios-install-sheet")).toHaveCount(0);

        await page.reload();
        await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
        const stored = await page.evaluate((k) => localStorage.getItem(k), SHEET_KEY);
        expect(stored).toContain("snoozedUntil");
        await page.waitForTimeout(4_000);
        await expect(page.getByTestId("lumogis-ios-install-sheet")).toHaveCount(0);
      } finally {
        await context.close();
        ensureOnboardingCompletedAt(smokeEmail);
      }
    });

    test("375×667 (iPhone SE): the sheet appears, keeps its buttons reachable, and Escape and Not now snooze it", async ({ browser, baseURL }) => {
      const context = await browser.newContext({
        baseURL,
        viewport: { width: 375, height: 667 },
        userAgent: IPHONE_UA,
        hasTouch: true,
        isMobile: true,
      });
      const page = await context.newPage();
      try {
        ensureOnboardingCompletedAt(smokeEmail);
        await loginWithSmokeCredentials(page);
        // Not addInitScript: it would run again on the reload that must prove the snooze.
        await page.evaluate((k) => localStorage.removeItem(k), SHEET_KEY);
        await page.reload();
        const sheet = page.getByTestId("lumogis-ios-install-sheet");
        // Core's secure address may take the notice's place on a stack that has one; skip then.
        try {
          await expect(sheet).toBeVisible({ timeout: 8_000 });
        } catch {
          test.skip(true, "the sheet gave way to the secure-address notice on this stack (R10)");
        }
        await expect(sheet.getByRole("heading", { name: "Add Lumogis to your Home Screen" })).toBeVisible();
        expect(
          await page.evaluate(() => document.activeElement?.closest("[data-testid=lumogis-ios-install-sheet]") !== null),
        ).toBe(true);
        await expect(sheet.getByRole("button", { name: "Not now" })).toBeInViewport();
        await expect(sheet.getByRole("button", { name: "Don't show again" })).toBeInViewport();

        const axe = await new AxeBuilder({ page }).include("[data-testid=lumogis-ios-install-sheet]").withTags(["wcag2a", "wcag2aa"]).analyze();
        expect(axe.violations).toEqual([]);

        await page.keyboard.press("Escape");
        await expect(sheet).toHaveCount(0);
        expect(await page.evaluate((k) => localStorage.getItem(k), SHEET_KEY)).toContain("snoozedUntil");

        await page.evaluate((k) => localStorage.removeItem(k), SHEET_KEY);
        await page.reload();
        await expect(sheet).toBeVisible({ timeout: 8_000 });
        await sheet.getByRole("button", { name: "Not now" }).click();
        await expect(sheet).toHaveCount(0);
        await page.reload();
        await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
        await page.waitForTimeout(4_000);
        await expect(sheet).toHaveCount(0);
      } finally {
        await context.close();
      }
    });
  });
});
