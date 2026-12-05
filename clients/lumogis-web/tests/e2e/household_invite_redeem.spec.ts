// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1011 — the real invite journey, live with no mocks, at desktop and phone width:
// the admin makes an invite link in the UI, a fresh browser opens it and joins, the new member
// signs out and signs in again, and the used link no longer offers sign-up.
//
// Each viewport uses its own throwaway invitee (`e2e-invitee-<label>-<time>@example.com`), so it
// never touches DEMO_MEMBER and can run beside every other spec. Serial per viewport.
//
// What this spec does NOT prove, on purpose (the vacuous-test principle): the token's single use,
// its expiry and its hashing are server rules proven in pytest
// (orchestrator/tests/test_invites_routes.py, test_user_invites_service.py). That the token leaves
// the browser's history after the peek is Later in LUM-933. The negative case here asserts the
// page's STRUCTURE (an alert and no sign-up form), not the server's wording.

import { randomUUID } from "node:crypto";

import { test, expect, type BrowserContext, type Page } from "@playwright/test";

import { dismissOnboardingIfPresent, hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

async function signOut(page: Page): Promise<void> {
  // Wide screen: the account menu in the sidebar. Phone (390 px): the "More" tab opens a sheet
  // that holds "Sign out" (see shell_nav.spec.ts); a plain member has no More tab, because
  // Settings is the fifth tab, and signs out at the end of /settings instead (SettingsHome).
  // LUM-1011: the only divergence between the two runs.
  const account = page.getByRole("button", { name: "Account menu" });
  const more = page.getByRole("navigation", { name: "Primary navigation" }).getByRole("button", { name: /^More/ });
  if (await account.isVisible().catch(() => false)) {
    await account.click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
  } else if (await more.isVisible().catch(() => false)) {
    await more.click();
    await page.getByRole("dialog", { name: "More" }).getByRole("button", { name: "Sign out" }).click();
  } else {
    await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Settings" }).click();
    await page.getByRole("button", { name: "Sign out" }).click();
  }
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible({ timeout: 15_000 });
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1011 invite and first sign-in (${vp.label})`, () => {
    // One invite, used once: the steps share it and must run in order.
    test.describe.configure({ mode: "serial", timeout: 180_000 });
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    // Fresh per run of the serial group (set in R1), so `--repeat-each` never reuses an invitee.
    let inviteeEmail = "";
    let inviteePassword = "";
    let inviteUrl = "";

    async function freshContext(browser: import("@playwright/test").Browser, baseURL: string | undefined) {
      return browser.newContext({ baseURL, viewport: vp.size });
    }

    test("R1 admin mints a member invite in the UI and gets a link", async ({ page, baseURL }) => {
      inviteeEmail = `e2e-invitee-${vp.label}-${Date.now()}@example.com`;
      inviteePassword = `pw-${randomUUID()}`;
      inviteUrl = "";
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/members");
      await page.getByRole("button", { name: "Invite member" }).click();
      await expect(page.getByRole("heading", { name: "Invite member" })).toBeVisible();
      await page.getByRole("button", { name: "Generate invite link" }).click();

      const link = page.locator("#invite-link");
      await expect(link).toBeVisible({ timeout: 30_000 });
      inviteUrl = await link.inputValue();
      expect(inviteUrl).toContain("/invite?token=");
      // No pinned origin on this stack: the UI makes the relative URL absolute.
      expect(inviteUrl.startsWith(baseURL ?? "http")).toBe(true);
    });

    test("R2 a fresh context opens the link, sets email and password, and lands signed in on /chat", async ({
      browser,
      baseURL,
    }) => {
      expect(inviteUrl, "R1 must have produced a link").not.toBe("");
      const context = await freshContext(browser, baseURL);
      try {
        const page = await context.newPage();
        await page.goto(inviteUrl);
        await expect(page.getByRole("heading", { name: "Join household" })).toBeVisible({ timeout: 30_000 });
        await page.locator("#invite-email").fill(inviteeEmail);
        await page.locator("#invite-password").fill(inviteePassword);
        await page.getByRole("button", { name: "Create account" }).click();

        await page.waitForURL(/\/chat$/, { timeout: 60_000 });
        await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
        // The invitee's first run shows the welcome dialog; dismiss it.
        await expect(page.getByRole("dialog")).toBeVisible({ timeout: 30_000 });
        await dismissOnboardingIfPresent(page);
      } finally {
        await context.close();
      }
    });

    test("R3 the new member signs out and signs in again with the same password; a reload keeps the session", async ({
      browser,
      baseURL,
    }) => {
      const context = await freshContext(browser, baseURL);
      try {
        const page = await context.newPage();
        await page.goto("/");
        await expect(page.getByLabel("Email")).toBeVisible();
        await page.getByLabel("Email").fill(inviteeEmail);
        const pw = page.getByLabel("Password", { exact: true });
        await pw.fill(inviteePassword);
        await pw.press("Enter");
        await page.waitForURL(/\/chat$/, { timeout: 60_000 });
        await dismissOnboardingIfPresent(page);

        await signOut(page);
        await page.getByLabel("Email").fill(inviteeEmail);
        const again = page.getByLabel("Password", { exact: true });
        await again.fill(inviteePassword);
        await again.press("Enter");
        // Sign-out leaves the URL on /chat (the form replaces the page), so the URL proves nothing:
        // wait for the signed-in shell, or a reload below would cut the sign-in off mid-flight.
        await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
        await expect(page.getByRole("heading", { name: "Sign in" })).toHaveCount(0);

        await page.reload();
        await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
        await expect(page.getByRole("heading", { name: "Sign in" })).toHaveCount(0);
      } finally {
        await context.close();
      }
    });

    test("R4 (negative) the used link no longer offers sign-up", async ({ browser, baseURL }) => {
      expect(inviteUrl, "R1 must have produced a link").not.toBe("");
      const context: BrowserContext = await freshContext(browser, baseURL);
      try {
        const page = await context.newPage();
        await page.goto(inviteUrl);
        await expect(page.getByRole("heading", { name: "Join household" })).toBeVisible({ timeout: 30_000 });
        // By structure, not by text: an alert is shown and the sign-up form is not.
        await expect(page.getByRole("alert")).toBeVisible({ timeout: 30_000 });
        await expect(page.locator("#invite-password")).toHaveCount(0);
        await expect(page.getByRole("button", { name: "Create account" })).toHaveCount(0);
      } finally {
        await context.close();
      }
    });
  });
}
