// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1088 — Settings → Health and backups: the in-app update panel (release notes, a
// refusal with its reason, Update now behind a confirmation, progress through a Core
// restart, the outcome), on desktop and on a phone-sized screen.
//
// Hybrid: smoke login on a live stack + `page.route` mocks for /api/v1/admin/update and
// the update-status check. The mocks walk the page through its states; what is asserted
// is the page's behaviour (which controls appear, the confirmation gate, what request
// Update now sends, that it says "Reconnecting…" while Core is away, what it says at the
// end), not the states themselves.
//
// Run (see `make web-e2e-prove`):
//   export LUMOGIS_WEB_SMOKE_EMAIL=...  LUMOGIS_WEB_SMOKE_PASSWORD='...'  # >= 12 chars
//   export LUMOGIS_E2E_EXPECT_ADMIN=1
//   npx playwright test tests/e2e/admin_app_update.spec.ts --project=chromium-smoke-shared-user
//
// NOT covered here, on purpose (vacuous-test principle: do not assert server-computed
// logic through the browser). This spec does NOT prove that an update works:
//   - which refusal the server picks, the manifest rules, the audit rows and the run
//     derivation: pytest (test_app_update.py, test_api_v1_admin_update.py).
//   - every step of the updater, its rollback and its signals: the shell tests against a
//     fake docker (test_release_update_script.py) and the live proof on an isolated stack
//     (scripts/update/live-proof-app-update.sh).
//   - the polling cadence and its back-off: Vitest with fake timers (AppUpdatePanel.test.tsx).
//   - macOS / Docker Desktop: not run (the updater relies on same-path bind mounts).
// The member case below is live, not mocked: a request with no session must be refused.

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const expectAdmin =
  process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1"
    ? ""
    : "Set LUMOGIS_E2E_EXPECT_ADMIN=1 (admin smoke user required).";

const RUN_ID = "9f2c4e1a7b3d5f60";

function appState(over: Record<string, unknown> = {}) {
  return {
    current_version: "0.18.0",
    latest_version: "0.18.1",
    release_url: "https://github.com/lumogis/lumogis/releases/tag/v0.18.1",
    notes_markdown: "Fixes a thing.\n\n- one\n- two",
    notes_truncated: false,
    can_update: true,
    refusal: null,
    run: null,
    ...over,
  };
}

function run(over: Record<string, unknown> = {}) {
  return {
    run_id: RUN_ID,
    phase: "downloading",
    result: null,
    code: null,
    from_version: "0.18.0",
    target_version: "0.18.1",
    snapshot_id: null,
    safety_snapshot_id: null,
    restored: false,
    started_at: "2026-12-16T21:45:00Z",
    health_timeout_sec: 600,
    derived: false,
    ...over,
  };
}

/** The check the card hangs on: a newer release exists. */
async function mockUpdateStatus(page: Page): Promise<void> {
  await page.route("**/api/v1/admin/diagnostics/update-status", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        current_version: "0.18.0",
        latest_version: "0.18.1",
        update_available: true,
        checked: true,
        checked_at: "2026-12-16T21:00:00Z",
        release_url: "https://github.com/lumogis/lumogis/releases/tag/v0.18.1",
        error: null,
      }),
    }),
  );
}

async function openHealth(page: Page): Promise<void> {
  await page.goto("/settings/health");
  await expect(page.getByRole("heading", { level: 1, name: "Health and backups" })).toBeVisible();
}

async function refusalShown(page: Page): Promise<void> {
  await mockUpdateStatus(page);
  await page.route("**/api/v1/admin/update", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(appState({ can_update: false, refusal: { code: "backups_off", manual_steps: [] } })),
    }),
  );
  await openHealth(page);
  const card = page.getByTestId("app-update-refusal");
  await expect(card).toContainText("Backups are turned off");
  await expect(page.getByRole("button", { name: "Update now" })).toHaveCount(0);
}

async function updateThroughRestart(page: Page): Promise<void> {
  await mockUpdateStatus(page);
  const posts: unknown[] = [];
  let started = false;
  let polls = 0;
  await page.route("**/api/v1/admin/update", async (route) => {
    const req = route.request();
    if (req.method() === "POST") {
      posts.push(req.postDataJSON());
      started = true;
      await route.fulfill({ status: 202, contentType: "application/json", body: JSON.stringify({ run_id: RUN_ID }) });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(appState(started ? { run: run({ phase: "restarting" }) } : {})),
    });
  });
  await page.route("**/api/v1/admin/update/run", async (route) => {
    polls += 1;
    if (polls === 1) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ run: run({ phase: "backing_up" }) }) });
    } else if (polls <= 3) {
      await route.abort("failed"); // Core is restarting
    } else {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ run: run({ phase: "done", result: "succeeded" }) }),
      });
    }
  });

  await openHealth(page);
  await expect(page.getByTestId("app-update-notes")).toContainText("Fixes a thing.");
  await page.getByRole("button", { name: "Update now" }).click();
  // The confirmation comes first; nothing is sent until it is accepted.
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("takes a backup");
  await expect(dialog).toContainText("may be lost");
  expect(posts).toHaveLength(0);
  await dialog.getByRole("button", { name: "Update", exact: true }).click();
  expect(posts).toEqual([{ target_version: "0.18.1" }]);

  await expect(page.getByTestId("app-update-progress")).toContainText("Updating to 0.18.1");
  await expect(page.getByText(/Lumogis is restarting… reconnecting/)).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("Updated to 0.18.1.")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Reload" })).toBeVisible();
}

async function rolledBack(page: Page): Promise<void> {
  await mockUpdateStatus(page);
  await page.route("**/api/v1/admin/update", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(
        appState({
          can_update: true,
          run: run({
            phase: "done",
            result: "rolled_back",
            code: "health_failed",
            restored: true,
            snapshot_id: "20261216-214500",
          }),
        }),
      ),
    }),
  );
  await openHealth(page);
  const outcome = page.getByTestId("app-update-outcome");
  await expect(outcome).toContainText("Went back to 0.18.0");
  await expect(outcome).toContainText("restored the backup from 2026-12-16 21:45");
}

test.describe("LUM-1088 in-app update panel", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!!expectAdmin, expectAdmin);

  test("desktop: a refusal says why and offers no button", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await refusalShown(page);
  });

  test("desktop: Update now asks first, then follows the run through a restart", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await updateThroughRestart(page);
  });

  test("desktop: a rollback is explained", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await rolledBack(page);
  });

  test("the update routes refuse a request with no session (a member never gets them either)", async ({ request }) => {
    for (const [method, path] of [
      ["GET", "/api/v1/admin/update"],
      ["GET", "/api/v1/admin/update/run"],
      ["POST", "/api/v1/admin/update"],
    ] as const) {
      const res = await request.fetch(path, { method, data: method === "POST" ? { target_version: "0.0.1" } : undefined });
      expect([401, 403], `${method} ${path}`).toContain(res.status());
    }
  });

  test.describe("mobile (390x844)", () => {
    test.use({ viewport: { width: 390, height: 844 } });

    test("the panel fits a phone with no sideways scroll", async ({ page }) => {
      await loginWithSmokeCredentials(page);
      await refusalShown(page);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(0);
    });

    test("Update now and its confirmation work on a phone", async ({ page }) => {
      await loginWithSmokeCredentials(page);
      await updateThroughRestart(page);
    });
  });
});
