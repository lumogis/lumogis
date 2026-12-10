// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-981 — the first visitor creates the admin account, in a real browser.
// LUM-1011 — this is also the CI lane's `setup-claim` Playwright project: it claims the fresh
// stack once, and every other spec then runs against the claimed install.
//
// Runs only against an UNCLAIMED Lumogis (a fresh checkout stack: `cp .env.example .env`,
// `docker compose up -d`, nobody has opened it yet; in CI, tests/compose/docker-compose.web-e2e-fresh.yml).
// Skipped unless LUMOGIS_E2E_SETUP_BASE_URL is set, because the claim happens once per install
// and cannot be repeated against a shared smoke stack.
//
//   LUMOGIS_E2E_SETUP_BASE_URL=http://localhost:8090 \
//   LUMOGIS_E2E_SETUP_EMAIL=admin@example.com LUMOGIS_E2E_SETUP_PASSWORD='<12+ chars>' \
//     npx playwright test --project=setup-claim
//
// One install, one claim, so the tests run in ONE serial order:
//   P3 the setup page fits the viewport (1280), P3 (390),
//   P1 the claim itself (once; at 390 by default),
//   P2 setup is closed for a new context (1280), P2 (390).
// P3 runs before the claim because the setup page is only there while the install is unclaimed;
// P2 runs after because it needs the install claimed.
//
// The claim viewport is LUMOGIS_E2E_SETUP_CLAIM_VIEWPORT ("390" by default, "1280" allowed;
// anything else throws). The full claim at 1280 is not run on every push: to prove it, set the
// env and use a fresh stack (Later in LUM-1011).
//
// NOT covered here, on purpose (the vacuous-test principle): that exactly one admin can ever be
// created. That is a server rule, proven at the database level in
// orchestrator/tests/integration/test_instance_setup_live.py (L1-L3). This file asserts only
// what the browser does: the redirect, the form, the signed-in shell, and the reload.
//
// The overflow measure is the `document.body` form on purpose (see forgot_password.spec.ts):
// the `documentElement` form reads 0 under `overflow-x: hidden`.

import { test, expect } from "@playwright/test";

const baseURL = process.env.LUMOGIS_E2E_SETUP_BASE_URL ?? "";
const email = process.env.LUMOGIS_E2E_SETUP_EMAIL ?? "admin@example.com";
const password = process.env.LUMOGIS_E2E_SETUP_PASSWORD ?? "correct-horse-battery-staple";

const VIEWPORTS = {
  "1280": { width: 1280, height: 800 },
  "390": { width: 390, height: 844 },
} as const;

type ViewportLabel = keyof typeof VIEWPORTS;

const claimLabel = process.env.LUMOGIS_E2E_SETUP_CLAIM_VIEWPORT ?? "390";
if (claimLabel !== "390" && claimLabel !== "1280") {
  throw new Error(`LUMOGIS_E2E_SETUP_CLAIM_VIEWPORT must be "390" or "1280", got "${claimLabel}".`);
}
const claimViewport = VIEWPORTS[claimLabel as ViewportLabel];

test.skip(!baseURL, "Set LUMOGIS_E2E_SETUP_BASE_URL to an unclaimed Lumogis to run the setup spec.");

test.describe("LUM-981 first-admin setup", () => {
  // One install, one claim: the steps share it and must run in this order.
  test.describe.configure({ mode: "serial" });
  test.use({ baseURL });

  for (const label of ["1280", "390"] as const) {
    test(`P3 the setup page fits the viewport (${label})`, async ({ page }) => {
      await page.setViewportSize(VIEWPORTS[label]);
      await page.goto("/setup");
      await expect(page.getByRole("heading", { name: "Create the admin account" })).toBeVisible();
      const fits = await page.evaluate(() => document.body.scrollWidth <= document.body.clientWidth);
      expect(fits).toBe(true);
    });
  }

  test(`P1 the first visitor lands on setup, creates the admin and stays signed in (${claimLabel})`, async ({
    page,
  }) => {
    await page.setViewportSize(claimViewport);
    await page.goto("/");
    await expect(page).toHaveURL(/\/setup$/);
    await expect(page.getByRole("heading", { name: "Create the admin account" })).toBeVisible();

    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByLabel("Confirm password").fill(password);
    await page.getByRole("button", { name: "Create account" }).click();

    await expect(page).toHaveURL(/\/chat$/, { timeout: 60_000 });
    await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
    // OnboardingGate runs for the new admin.
    await expect(page.getByRole("dialog")).toBeVisible({ timeout: 30_000 });

    await page.reload();
    await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
    await expect(page.getByRole("heading", { name: "Sign in" })).toHaveCount(0);
  });

  for (const label of ["1280", "390"] as const) {
    test(`P2 a new browser context finds setup closed and sees the sign-in form (${label})`, async ({
      browser,
    }) => {
      const context = await browser.newContext({ baseURL, viewport: VIEWPORTS[label] });
      try {
        const page = await context.newPage();
        await page.goto("/setup");
        await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
        await expect(page.getByRole("heading", { name: "Create the admin account" })).toHaveCount(0);
        await expect(page).not.toHaveURL(/\/setup$/);
      } finally {
        await context.close();
      }
    });
  }
});
