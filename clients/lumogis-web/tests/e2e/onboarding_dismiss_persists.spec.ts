// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-315 — first-run onboarding dismiss persists after reload (LUM-165).
// Same smoke creds contract as first_slice / admin_shell.
//
// Reset approach: before each test, clear `users.onboarding_completed_at` for the
// smoke user via host psql (CI publishes postgres) or compose exec fallback.

import { test, expect, type Page } from "@playwright/test";

import { INSTALL_COPY } from "../../src/copy/install";
import { resetOnboardingCompletedAt } from "./e2e-postgres";
import {
  hasSmokeCreds,
  loginWithSmokeCredentials,
  smokeCredsSkipMessage,
  smokeEmail,
} from "./smoke-auth";

async function expectOnboardingModalVisible(page: Page): Promise<void> {
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible({ timeout: 30_000 });
  await expect(dialog.getByRole("heading", { name: "Welcome" })).toBeVisible();
}

async function expectOnboardingModalHidden(page: Page): Promise<void> {
  await expect(page.getByRole("dialog")).toHaveCount(0, { timeout: 30_000 });
}

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

for (const vp of VIEWPORTS) {
  test.describe(`LUM-315 onboarding dismiss persists after reload (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.describe.configure({ mode: "serial" });

    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test.beforeEach(() => {
      resetOnboardingCompletedAt(smokeEmail);
    });

    test("Skip dismisses onboarding and modal stays hidden after reload", async ({ page }) => {
      await loginWithSmokeCredentials(page, { dismissOnboarding: false });
      await expectOnboardingModalVisible(page);

      await page.getByRole("button", { name: /^skip$/i }).click({ force: true });
      await expectOnboardingModalHidden(page);

      await page.reload();
      await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
      await expectOnboardingModalHidden(page);
    });

    // LUM-282 / LUM-854 / LUM-1009. The handoff replaced a button that navigated
    // behind an overlay that never closed. This asserts the modal goes, the page is
    // reachable, onboarding stays completed, and that focus lands on the Library
    // heading (the tour's "Upload a file" step; LUM-1009 moved it from Sources). (Until LUM-993 Pass 7 it also simulated the old frame's late
    // `inert` release; the ui Dialog has no such window.)
    test("the handoff completes onboarding and lands on a usable /documents", async ({ page }) => {
      await loginWithSmokeCredentials(page, { dismissOnboarding: false });
      await expectOnboardingModalVisible(page);

      const dialog = page.getByRole("dialog");
      await dialog.getByRole("button", { name: /^next$/i }).click({ force: true });
      const handoff = dialog.getByRole("button", { name: /Upload a file — this finishes the tour/ });
      await expect(handoff).toBeVisible();

      // LUM-993 Pass 7: the onboarding modal is a ui Dialog now. The old hand-made
      // frame set `inert` on #root and released it a tick late, which is the race
      // the Sources heading's focus retry existed for; this test used to hold that
      // `inert` to prove the retry. The Dialog never sets `inert` on #root, so the
      // simulation no longer applies. What the person needs is still checked
      // below: after the hand-off, focus lands on the Sources page heading.
      await handoff.click({ force: true });
      await expect(page).toHaveURL(/\/documents$/, { timeout: 60_000 });

      await expectOnboardingModalHidden(page);
      await expect(page.getByRole("heading", { level: 1, name: "Library" })).toBeVisible({
        timeout: 15_000,
      });
      await expect(page.locator("#root")).not.toHaveAttribute("inert", /.*/);

      await expect
        .poll(() => page.evaluate(() => document.activeElement?.tagName ?? null), {
          timeout: 10_000,
        })
        .toBe("H1");
      expect(
        await page.evaluate(() => document.activeElement?.textContent?.trim() ?? null),
      ).toBe("Library");
      await page.reload();
      await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
      await expectOnboardingModalHidden(page);
    });

    test("Done dismisses onboarding and modal stays hidden after reload", async ({ page }) => {
      await loginWithSmokeCredentials(page, { dismissOnboarding: false });
      await expectOnboardingModalVisible(page);

      const dialog = page.getByRole("dialog");
      await dialog.getByRole("button", { name: /^next$/i }).click({ force: true });
      await expect(dialog.getByRole("heading", { name: "Add a first document" })).toBeVisible();
      await dialog.getByRole("button", { name: /^next$/i }).click({ force: true });
      await expect(dialog.getByRole("heading", { name: "Local or online AI" })).toBeVisible();
      await dialog.getByRole("button", { name: /^next$/i }).click({ force: true });
      // LUM-988: the phone step sits before Done (default Playwright desktop, so it shows).
      await expect(dialog.getByRole("heading", { name: "Use Lumogis on your phone" })).toBeVisible();
      // The step's title shows at once, but its address and QR code load after it, and the
      // centred dialog grows and moves its buttons. A forced click on Next before that lands
      // where the button was (CI run 50431860994, both attempts), so wait for the step to settle:
      // a QR code when an address is known, the "can't open localhost" line on a loopback page
      // (CI opens Web at localhost, so it never draws a code: run 50442081229).
      await expect(
        dialog.getByRole("img", { name: /^QR code for / }).or(dialog.getByText(INSTALL_COPY.tourNoAddress)),
      ).toBeVisible({ timeout: 15_000 });
      await dialog.getByRole("button", { name: /^next$/i }).click({ force: true });
      await expect(dialog.getByRole("heading", { name: "Done" })).toBeVisible();

      await dialog.getByRole("button", { name: /^done$/i }).click({ force: true });
      await expectOnboardingModalHidden(page);

      await page.reload();
      await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
      await expectOnboardingModalHidden(page);
    });
  });
}
