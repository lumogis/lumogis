// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-178 / LUM-413 — admin System status panel (read-only stack health).
// LUM-487 — DR backup card on system status (Playwright).
// Requires smoke admin user and a running stack (orchestrator + optional stack-control).
//
//   export LUMOGIS_WEB_SMOKE_EMAIL=...
//   export LUMOGIS_WEB_SMOKE_PASSWORD='...'   # ≥12 chars
//   export LUMOGIS_E2E_EXPECT_ADMIN=1
//
// Optional: PLAYWRIGHT_BASE_URL=http://127.0.0.1

import { test, expect } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const expectAdmin =
  process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1"
    ? ""
    : "Set LUMOGIS_E2E_EXPECT_ADMIN=1 (admin smoke user required).";

test.describe("LUM-178 admin system status", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!!expectAdmin, expectAdmin);

  test("system-status panel loads for admin", async ({ page }) => {
    await loginWithSmokeCredentials(page);

    await page.goto("/settings/health");
    await expect(page).toHaveURL(/\/settings\/health$/);
    await expect(page.getByRole("heading", { level: 1, name: "Health and backups" })).toBeVisible();

    const section = page.getByTestId("system-status");
    await expect(section).toBeVisible();

    await expect(section.getByText(/^loading/i)).toHaveCount(0, { timeout: 60_000 });

    // LUM-1011: this spec never ran in CI before (no admin gate) and had gone stale. The panel is
    // definition lists since LUM-993, not tables, and a fresh stack shows an alert in the Backups
    // card ("No DR snapshots directory yet") beside a fully loaded Services card, so "an alert means
    // the panel failed to load" no longer holds. Assert the cards that mean "loaded" instead.
    await expect(section.getByRole("heading", { name: /^services$/i, level: 2 })).toBeVisible({
      timeout: 5_000,
    });
    await expect(section.getByRole("heading", { name: /^disk space$/i, level: 2 })).toBeVisible();
    // LUM-1061: the local AI models moved to Settings → AI models; Data check is a section here.
    await expect(section.getByRole("region", { name: "Data check" })).toBeVisible();
    // One of the services Core always knows about, so an empty Services card cannot pass.
    await expect(section.getByRole("term").filter({ hasText: /^Orchestrator$/ })).toBeVisible();
  });

  test("shows DR backup panel for admin", async ({ page }) => {
    await loginWithSmokeCredentials(page);

    await page.goto("/settings/health");
    await expect(page).toHaveURL(/\/settings\/health$/);
    await expect(page.getByRole("heading", { level: 1, name: "Health and backups" })).toBeVisible();

    const section = page.getByTestId("system-status");
    await expect(section).toBeVisible();

    await expect(section.getByText(/^loading/i)).toHaveCount(0, { timeout: 60_000 });

    await expect(
      section.getByRole("heading", { name: /^backups$/i, level: 2 }),
    ).toBeVisible({ timeout: 15_000 });

    await expect(section.getByText(/^last backup$/i)).toBeVisible();

    // LUM-892: the card lists what the backup covers and what it does not. Which
    // items sit in which list is computed by Core (vacuous to assert here, see the
    // Vitest cases and test_backup_status_service.py), so only the headings are
    // checked. The DR card is not in the mobile Playwright project's matrix today.
    await expect(section.getByRole("heading", { name: /^covered$/i, level: 3 })).toBeVisible();
    await expect(section.getByRole("heading", { name: /^not covered$/i, level: 3 })).toBeVisible();
  });

  test("the Settings menu links to health and backups", async ({ page }) => {
    await loginWithSmokeCredentials(page);

    await page.goto("/settings/members");
    await expect(page).toHaveURL(/\/settings\/members$/);

    await page
      .getByRole("navigation", { name: "Settings" })
      .getByRole("link", { name: "Health and backups" })
      .click();

    await expect(page).toHaveURL(/\/settings\/health$/);
    await expect(page.getByRole("heading", { level: 1, name: "Health and backups" })).toBeVisible();
  });

  // LUM-1047: the "How answers were rated" card shows friendly model names and counts. The counts
  // route and the model catalog are MOCKED: what Core counts is proved in pytest.
  // LUM-1061 (ADR 309): the card moved from Health and backups to Settings → AI models.
  test("shows how answers were rated, per model", async ({ page }) => {
    await page.route("**/api/v1/admin/answer-ratings", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ models: [{ model: "mock-a", up: 3, down: 1 }] }),
      }),
    );
    await page.route("**/api/v1/models", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ models: [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true }] }),
      }),
    );
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/models");
    const card = page.getByRole("region", { name: "How answers were rated" });
    await expect(card).toBeVisible({ timeout: 30_000 });
    await expect(card.getByRole("row", { name: /Local · Mock A/ })).toContainText("31");
  });
});
