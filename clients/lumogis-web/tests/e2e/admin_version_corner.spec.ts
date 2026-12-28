// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The admin's version corner (LUM-1080): "Lumogis v…" at the foot of the desktop
// sidebar with a popover, a red dot on the phone's More (or Settings) tab when a
// newer release is out, and nothing at all, not even the request, for a member.
// Same smoke creds as admin_shell; branches on whether the smoke user is an admin.
//
// Not asserted here: whether the running version is really behind GitHub. That
// comparison is server logic (covered by the orchestrator's update-check tests);
// the tests that show the red mark stub the endpoint with a fixed answer and only
// check how the client renders it.

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const UPDATE_STATUS = "**/api/v1/admin/diagnostics/update-status";

const UPDATE_OUT = {
  current_version: "0.17.0",
  latest_version: "v99.0.0",
  update_available: true,
  checked: true,
  checked_at: "2026-12-10T08:00:00Z",
  release_url: "https://github.com/lumogis/lumogis/releases/tag/v99.0.0",
  error: null,
};

/** Count requests to the update-status endpoint; register before signing in. */
function countUpdateStatusRequests(page: Page): () => number {
  let n = 0;
  page.on("request", (req) => {
    if (req.url().includes("/api/v1/admin/diagnostics/update-status")) n += 1;
  });
  return () => n;
}

async function isAdmin(page: Page): Promise<boolean> {
  await page.goto("/settings/members");
  await page.getByRole("heading", { level: 1 }).waitFor({ timeout: 60_000 });
  return page.url().includes("/settings/members");
}

test.describe("Admin version corner (desktop)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 1280, height: 800 } });

  test("an admin sees the version and its popover; a member sees nothing and never asks", async ({ page }) => {
    const updateRequests = countUpdateStatusRequests(page);
    await loginWithSmokeCredentials(page);
    const admin = await isAdmin(page);
    await page.goto("/chat");
    const corner = page.getByTestId("version-corner");
    if (admin) {
      await expect(corner).toBeVisible({ timeout: 30_000 });
      await expect(corner).toHaveText(/^Lumogis v\d/);
      await corner.click();
      // Whether a link shows depends on the live answer; the popover always names the version.
      await expect(page.getByRole("dialog")).toContainText(/Lumogis/);
    } else {
      await expect(page.getByRole("link", { name: "Chat" }).first()).toBeVisible({ timeout: 60_000 });
      await page.goto("/search");
      await expect(page.getByRole("link", { name: "Search" }).first()).toBeVisible({ timeout: 60_000 });
      await expect(corner).toHaveCount(0);
      expect(updateRequests()).toBe(0);
    }
  });

  test("with a newer release out, the line carries the red mark and links to Health", async ({ page }) => {
    await page.route(UPDATE_STATUS, (r) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(UPDATE_OUT) }));
    await loginWithSmokeCredentials(page);
    test.skip(!(await isAdmin(page)), "the smoke user is not an admin");
    await page.goto("/chat");
    const corner = page.getByTestId("version-corner");
    await expect(corner).toHaveAccessibleName(/update available/);
    await expect(page.getByTestId("version-corner-alert")).toBeVisible();
    await corner.click();
    const pop = page.getByRole("dialog");
    await expect(pop.getByText("Lumogis 99.0.0 is out")).toBeVisible();
    await expect(pop.getByRole("link", { name: "How to update" })).toHaveAttribute("href", "/settings/health");
  });
});

test.describe("Admin version corner (phone)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test("no version on a phone; a red dot label on More or Settings only when an update is out", async ({ page }) => {
    await page.route(UPDATE_STATUS, (r) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(UPDATE_OUT) }));
    await loginWithSmokeCredentials(page);
    const admin = await isAdmin(page);
    await page.goto("/chat");
    // The sidebar is in the DOM but not displayed under 720 px.
    await expect(page.getByTestId("version-corner")).toBeHidden();
    const tabBar = page.locator(".lumogis-shell__bottom").getByRole("navigation", { name: "Primary navigation" });
    const flagged = tabBar.locator('[aria-label*="update available"]');
    if (admin) {
      await expect(flagged).toHaveCount(1, { timeout: 30_000 });
    } else {
      await expect(flagged).toHaveCount(0);
    }
  });
});
