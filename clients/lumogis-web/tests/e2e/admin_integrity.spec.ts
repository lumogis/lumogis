// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-970 — Data check (a section of Settings → Health and backups since LUM-1061): the nav reaches the page, and the page's own flows
// (see the counts, filter by kind, Remove with a confirmation, Run full check, the
// "already running" message) work on desktop and on a phone-sized screen.
//
// Hybrid: smoke login on a live stack + `page.route` mocks for /api/v1/admin/integrity.
// The mocks drive the page through its states; what is asserted is the page's behaviour
// (which request it sends, that a confirmation gates it, what it says), not the findings.
//
// NOT covered here, on purpose (vacuous-test principle: do not assert server-computed
// logic through the browser): which findings exist, what each action does to the
// stores, the lock and the audit rows. Those are proved by the pytest suites
// (test_integrity_routes.py, tests/integration/test_integrity_postgres.py); the page's
// rendering and confirm/cancel branches are in Vitest (AdminIntegrityView.test.tsx).
//
// Run (see `make web-e2e-prove`):
//   export LUMOGIS_WEB_SMOKE_EMAIL=...  LUMOGIS_WEB_SMOKE_PASSWORD='...'  # >= 12 chars
//   export LUMOGIS_E2E_EXPECT_ADMIN=1
//   npx playwright test tests/e2e/admin_integrity.spec.ts --project=chromium-smoke-shared-user

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const expectAdmin =
  process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1"
    ? ""
    : "Set LUMOGIS_E2E_EXPECT_ADMIN=1 (admin smoke user required).";

const STRAY = "/workspace/uploads/u1/stray.bin";

function finding(over: Record<string, unknown> = {}) {
  return {
    id: 1,
    kind: "file_untracked",
    area: "uploads",
    path: STRAY,
    user_id: "u1",
    detail: {},
    first_seen_at: "2026-11-24T04:30:00Z",
    last_seen_at: "2026-11-24T04:30:00Z",
    resolved_at: null,
    informational: false,
    actions: ["remove", "download"],
    actions_note: null,
    ...over,
  };
}

function summary(openUntracked: number) {
  return {
    enabled: true,
    schedule: "30 4 * * *",
    running: false,
    last_run: {
      id: 3,
      mode: "full",
      trigger: "schedule",
      started_at: "2026-11-24T04:30:00Z",
      finished_at: "2026-11-24T04:31:00Z",
      status: "done",
      counts: { kinds: {}, stats: {} },
      error: null,
    },
    open_counts: {
      file_untracked: openUntracked,
      file_missing: 0,
      document_no_vectors: 0,
      vectors_orphaned: 0,
      checksum_mismatch: 0,
    },
    checksum_last_full_pass_at: null,
  };
}

async function installMocks(page: Page): Promise<{ posts: { path: string; body: unknown }[] }> {
  const posts: { path: string; body: unknown }[] = [];
  let removed = false;
  let startedOnce = false;
  await page.route("**/api/v1/admin/integrity**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const json = (status: number, body: unknown) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (req.method() === "GET" && path.endsWith("/findings.csv")) {
      return route.fulfill({
        status: 200,
        contentType: "text/csv; charset=utf-8",
        headers: { "X-Lumogis-Export-Rows": "1" },
        body: "id,kind\r\n1,file_untracked\r\n",
      });
    }
    if (req.method() === "GET" && path.endsWith("/findings")) {
      return json(200, { findings: removed ? [] : [finding()], next_cursor: null });
    }
    if (req.method() === "GET") return json(200, summary(removed ? 0 : 1));
    posts.push({ path, body: req.postDataJSON() });
    if (path.endsWith("/runs")) {
      // The first start is accepted; a second one while it "runs" is refused.
      if (startedOnce) return json(409, { error: "integrity_check_running" });
      startedOnce = true;
      return json(202, { run_id: 4 });
    }
    if (path.endsWith("/actions/remove")) {
      removed = true;
      return json(200, {
        finding: finding({ resolved_at: "2026-11-24T05:00:00Z", actions: [] }),
        result: "moved to integrity-removed/2026-11-24/uploads/u1/stray.bin",
      });
    }
    return json(404, { detail: "not found" });
  });
  return { posts };
}

async function flows(page: Page): Promise<void> {
  await loginWithSmokeCredentials(page);
  const { posts } = await installMocks(page);
  await page.goto("/settings/data-check");
  // LUM-1061: the old address lands on the Data check section of Health and backups.
  await expect(page).toHaveURL(/\/settings\/health#data-check$/);
  await expect(page.getByRole("heading", { level: 1, name: "Health and backups" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Data check" })).toBeVisible();

  // The counts and the list.
  await expect(page.getByRole("button", { name: "All (1)" })).toBeVisible();
  await expect(page.getByTestId("finding-1")).toContainText(STRAY);

  // Download CSV: the browser saves a file named for the day (its contents are proved by
  // pytest; only the download plumbing is asserted here).
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download CSV" }).click();
  expect((await download).suggestedFilename()).toMatch(/^lumogis-data-check-\d{4}-\d{2}-\d{2}\.csv$/);

  // Remove: nothing is sent until the dialog is confirmed.
  await page.getByTestId("finding-1").getByRole("button", { name: "Remove" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("stays in backups until you delete that folder");
  expect(posts).toEqual([]);
  await dialog.getByRole("button", { name: "Remove" }).click();
  await expect(page.getByText(/moved to integrity-removed/)).toBeVisible();
  expect(posts).toEqual([{ path: "/api/v1/admin/integrity/findings/1/actions/remove", body: { confirm: true } }]);
  await expect(page.getByTestId("finding-1")).toHaveCount(0);

  // Run full check, then the same press again while it "runs" says so in words.
  await page.getByRole("button", { name: "Run full check" }).click();
  await expect(page.getByText("Check started.")).toBeVisible();
  expect(posts[1]).toEqual({ path: "/api/v1/admin/integrity/runs", body: { mode: "full" } });
  await page.getByRole("button", { name: "Run full check" }).click();
  await expect(page.getByText("A check is already running.")).toBeVisible();
}

test.describe("LUM-970 Data check", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!!expectAdmin, expectAdmin);

  test("desktop: counts, confirm-gated remove, run and the running message", async ({ page }) => {
    await flows(page);
  });

  test.describe("phone-sized screen", () => {
    test.use({ viewport: { width: 390, height: 844 } });

    test("mobile: the same flows, no horizontal overflow", async ({ page }) => {
      await flows(page);
      const { scrollW, clientW } = await page.evaluate(() => ({
        scrollW: document.documentElement.scrollWidth,
        clientW: document.documentElement.clientWidth,
      }));
      expect(scrollW).toBeLessThanOrEqual(clientW + 1);
    });
  });
});
