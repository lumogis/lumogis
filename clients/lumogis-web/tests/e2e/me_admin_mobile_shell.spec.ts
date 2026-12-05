// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Phase 2A — Me/Admin compact sub-shell (viewport ~390×844). Same creds contract as admin_shell.spec.
//
// "Sign out everywhere" (LUM-917) is checked here only up to Cancel. Confirming it revokes every
// session of the account, and the smoke suites share one account across parallel tests, so it
// would break the others mid-run. The confirm path is proven by the Vitest suite
// (SignOutEverywhereSection.test.tsx) and by the orchestrator tests (what the server revokes is
// not asserted through a browser).

import { test, expect } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import { expectNoPageHorizontalOverflow } from "./layout";

/** Page-level horizontal overflow — allow 1px subpixel tolerance. */
test.describe("Phase 2A mobile Me/Admin sub-shell", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("/settings/profile: phone page with a Settings back link, main visible, no page horizontal overflow", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/profile");
    await expect(page).toHaveURL(/\/settings\/profile$/);

    const main = page.locator("#lumogis-main");
    await expect(main).toBeVisible();
    await expect(main.getByRole("heading", { level: 1, name: "Profile" })).toBeVisible();

    // On a phone the side menu is hidden; the page has a "Settings" back link to the grouped index.
    await expect(page.getByRole("navigation", { name: "Settings" })).toBeHidden();
    await expect(page.getByTestId("settings-layout").getByRole("link", { name: "Settings", exact: true })).toBeVisible();
    await page.getByTestId("settings-layout").getByRole("link", { name: "Settings", exact: true }).click();
    await expect(page).toHaveURL(/\/settings$/);
    await expect(page.getByRole("link", { name: /^Download my data/ })).toBeVisible();
    await page.goBack();

    await expectNoPageHorizontalOverflow(page);
  });

  test("/settings/profile: Sign out everywhere opens a dialog that starts on Cancel, and Cancel is safe", async ({
    page,
  }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/profile");
    const main = page.locator("#lumogis-main");
    await expect(main.getByRole("heading", { level: 2, name: "Sign out everywhere" })).toBeVisible();

    await page.getByTestId("sign-out-everywhere-open").click();
    const consequence = page.getByTestId("sign-out-everywhere-consequence");
    await expect(consequence).toBeVisible();
    await expect(consequence).toContainText("including this one");
    await expect(consequence).toContainText("ntfy");

    // Real-browser half of the Vitest focus check: the safe button has focus first.
    const cancel = page.getByRole("button", { name: "Cancel" });
    await expect(cancel).toBeFocused();
    await expectNoPageHorizontalOverflow(page);

    await cancel.click();
    await expect(consequence).toBeHidden();
    await expect(main.getByRole("heading", { level: 1, name: "Profile" })).toBeVisible();
  });

  test("/settings/members: phone page + no page horizontal overflow when user is admin", async ({
    page,
  }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/members");
    await page.waitForURL(/\/settings\/(members|profile)$/, { timeout: 60_000 });
    // A non-admin is sent on to Profile once the user loads; wait for a title so it has settled.
    await page.getByRole("heading", { level: 1 }).waitFor({ timeout: 60_000 });

    if (!page.url().includes("/settings/members")) {
      test.skip(true, "Smoke user is not admin — cannot assert the members page on a phone.");
    }

    const main = page.locator("#lumogis-main");
    await expect(main).toBeVisible();
    await expect(main.getByRole("heading", { level: 1, name: "Members and invites" })).toBeVisible();

    // Household pages are listed in the phone index for an admin.
    await expect(page.getByTestId("settings-layout").getByRole("link", { name: "Settings", exact: true })).toBeVisible();
    await page.getByTestId("settings-layout").getByRole("link", { name: "Settings", exact: true }).click();
    await expect(page.getByRole("link", { name: /^Health and backups/ })).toBeVisible();
    await page.goBack();

    await expectNoPageHorizontalOverflow(page);
  });
});
