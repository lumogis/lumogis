// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-593 — Member audit log on mobile (viewport ~390×844).
// Companion to audit_log.spec.ts (desktop smoke, LUM-197).
// Smoke-credential-gated against a live stack.

import { test, expect } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import { expectNoPageHorizontalOverflow } from "./layout";

/** Page-level horizontal overflow — allow 1px subpixel tolerance. */
test.describe("LUM-593 mobile member audit log", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("/settings/activity: phone page, audit content, no horizontal overflow", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/activity");
    await expect(page).toHaveURL(/\/settings\/activity$/);

    const main = page.locator("#lumogis-main");
    await expect(main).toBeVisible();
    await expect(main.getByRole("heading", { level: 1, name: "Activity" })).toBeVisible();

    await expect(page.getByTestId("settings-layout").getByRole("link", { name: "Settings", exact: true })).toBeVisible();

    const table = page.getByRole("table");
    const empty = page.getByText(/no audit events match your filters/i);
    await expect(table.or(empty)).toBeVisible();

    await expectNoPageHorizontalOverflow(page);
  });
});
