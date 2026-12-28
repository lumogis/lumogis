// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-960 — the graph admin jobs in Settings, end to end on a live stack with sign-in on:
// the review queue and the household list of names reach Core's root routes through Caddy
// with a Bearer token (the legacy graph page could not).
//
// Nothing is mocked. Vacuous-test rule: this spec asserts reachability and the browser
// round trip with one seeded row, and nothing else. Queue contents, merge rules and range
// checks are computed on the server and covered by pytest; the merge path on a seeded
// ambiguous pair is not driven here (optional, nightly).
//
// Run (see `make web-e2e-prove`):
//   export LUMOGIS_WEB_SMOKE_EMAIL=...  LUMOGIS_WEB_SMOKE_PASSWORD='...'  # >= 12 chars
//   export LUMOGIS_E2E_EXPECT_ADMIN=1
//   npx playwright test tests/e2e/admin_kg_tools.spec.ts --project=chromium-smoke-shared-user

import { test, expect } from "@playwright/test";

import { seedStagedEntityForUser } from "./e2e-postgres";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage, smokeEmail } from "./smoke-auth";

const expectAdmin =
  process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1"
    ? ""
    : "Set LUMOGIS_E2E_EXPECT_ADMIN=1 (admin smoke user required).";

const rand = (): string => Math.random().toString(36).slice(2, 8);

test.describe("LUM-960 graph admin tools in Settings (live)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!!expectAdmin, expectAdmin);

  test("desktop: a waiting entry is listed and Discard removes it", async ({ page }) => {
    const name = `E2E LUM960 ${rand()}`;
    seedStagedEntityForUser(smokeEmail, name);
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/knowledge-graph");
    await expect(page.getByRole("heading", { name: "Needs a decision" })).toBeVisible({ timeout: 60_000 });
    const row = page.getByRole("listitem").filter({ hasText: name });
    await expect(row).toBeVisible();
    // Discard, not Keep: the shared smoke user is left with no new entry in What Lumogis knows.
    await row.getByRole("button", { name: "Discard" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Discard" }).click();
    await expect(page.getByRole("listitem").filter({ hasText: name })).toHaveCount(0);
  });

  test("desktop: a household name can be added and removed", async ({ page }) => {
    const phrase = `e2e lum960 ${rand()}`;
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/wont-learn?view=household");
    await expect(page.getByRole("heading", { name: "Household list" })).toBeVisible({ timeout: 60_000 });
    await page.getByLabel("Name to add").fill(phrase);
    await page.getByRole("button", { name: "Add", exact: true }).click();
    const row = page.getByRole("listitem").filter({ hasText: phrase });
    await expect(row).toBeVisible();
    await row.getByRole("button", { name: "Remove" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Remove" }).click();
    await expect(page.getByRole("listitem").filter({ hasText: phrase })).toHaveCount(0);
  });

  test.describe("mobile (390x844)", () => {
    test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

    test("the page reaches Fine-tuning without sideways scrolling", async ({ page }) => {
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/knowledge-graph");
      const tuning = page.getByRole("heading", { name: "Fine-tuning" });
      await tuning.scrollIntoViewIfNeeded();
      await expect(tuning).toBeVisible({ timeout: 60_000 });
      const fits = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
      expect(fits).toBe(true);
    });
  });
});
