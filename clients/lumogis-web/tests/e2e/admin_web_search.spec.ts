// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-56 — Admin → Web search on a Release install: the page's states, the disclosure before
// Turn on, the request Turn on sends, and the poll while Core restarts, at desktop (1280) and
// phone (390) width.
//
// Hybrid: smoke login on a live stack + `page.route` mocks for /api/v1/admin/web-search. The
// mocks walk the page through its states; what is asserted is the page's behaviour (which
// controls appear, the confirmation gate, which request it sends and with what body, no sideways
// scroll), not the states themselves.
//
// Run (see `make web-e2e-prove`):
//   export LUMOGIS_WEB_SMOKE_EMAIL=...  LUMOGIS_WEB_SMOKE_PASSWORD='...'  # >= 12 chars
//   export LUMOGIS_E2E_EXPECT_ADMIN=1
//   npx playwright test tests/e2e/admin_web_search.spec.ts --project=chromium-smoke-shared-user
//
// NOT covered here, on purpose (vacuous-test principle: do not assert server-computed logic
// through the browser): which state the server derives, when each button is available, the
// household privacy-level check behind `household_level_allows`, and the 409 refusals are
// proven by the backend tests (test_web_search_toggle.py, test_api_v1_admin_web_search.py); the
// exact polling cadence is Vitest with fake timers (AdminWebSearchView.test.tsx); a real Compose
// start and stop and a real search are the live proof on a release-shaped install.

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const expectAdmin =
  process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1"
    ? ""
    : "Set LUMOGIS_E2E_EXPECT_ADMIN=1 (admin smoke user required).";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

function status(state: string, over: Record<string, unknown> = {}) {
  const on = state === "on";
  const transient = state === "starting" || state === "stopping";
  return {
    state,
    install_kind: "release",
    turn_on: transient
      ? { available: false, block: "busy" }
      : on
        ? { available: false, block: "already_on" }
        : { available: true, block: null },
    turn_off: transient
      ? { available: false, block: "busy" }
      : on
        ? { available: true, block: null }
        : { available: false, block: "already_off" },
    failed_code: null,
    config_written: true,
    household_level_allows: true,
    ...over,
  };
}

/** off -> (enable) starting -> on -> (disable) stopping -> off; each GET after a write advances once. */
async function installMocks(
  page: Page,
  initial: Record<string, unknown>,
): Promise<{ posts: { path: string; body: unknown }[]; gets: () => number }> {
  const posts: { path: string; body: unknown }[] = [];
  let getCount = 0;
  let current: Record<string, unknown> = initial;
  let after: Record<string, unknown> | null = null;
  await page.route("**/api/v1/admin/web-search**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (req.method() === "GET") {
      getCount += 1;
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(current) });
      if (after) {
        current = after;
        after = null;
      }
      return;
    }
    posts.push({ path, body: req.postDataJSON() });
    if (path.endsWith("/enable")) {
      current = status("starting");
      after = status("on");
      await route.fulfill({ status: 202, contentType: "application/json", body: '{"state":"starting"}' });
      return;
    }
    if (path.endsWith("/disable")) {
      current = status("stopping");
      after = status("off");
      await route.fulfill({ status: 202, contentType: "application/json", body: '{"state":"stopping"}' });
      return;
    }
    await route.fulfill({ status: 409, contentType: "application/json", body: '{"detail":"busy"}' });
  });
  return { posts, gets: () => getCount };
}

const headline = (page: Page, text: string) => page.getByRole("status").filter({ hasText: text });

async function noSidewaysScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-56 admin web search (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
    test.skip(!!expectAdmin, expectAdmin);

    test("off: says what a restart does and the memory it uses, reads the disclosure, and Turn on posts {confirm: true}", async ({ page }) => {
      const { posts } = await installMocks(page, status("off"));
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/web-search");
      await expect(page.getByRole("heading", { level: 1, name: "Web search" })).toBeVisible();
      await expect(headline(page, "Web search is off.")).toBeVisible();
      await expect(page.getByText("Uses about half a gigabyte of memory.")).toBeVisible();
      await expect(page.getByTestId("web-search-restart-note")).toContainText("restarts Lumogis for a moment");
      await expect(page.getByRole("button", { name: "Turn off" })).toHaveCount(0);

      await page.getByRole("button", { name: "Turn on" }).click();
      const dialog = page.getByRole("alertdialog");
      await expect(dialog).toContainText("Documents, chats and answers are never sent.");
      expect(posts).toHaveLength(0);
      await noSidewaysScroll(page);
      await dialog.getByRole("button", { name: "Yes, turn on" }).click();

      await expect(headline(page, "Web search is starting")).toBeVisible();
      await expect(page.getByRole("button", { name: /Turn o/ })).toHaveCount(0);
      expect(posts[0]).toEqual({ path: "/api/v1/admin/web-search/enable", body: { confirm: true } });
    });

    test("a transient state polls on its own until it settles on, then Turn off asks first", async ({ page }) => {
      const { posts, gets } = await installMocks(page, status("off"));
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/web-search");
      await page.getByRole("button", { name: "Turn on" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Yes, turn on" }).click();
      // The page was not touched again: the next read comes from the poll (5 s).
      await expect(headline(page, "Web search is on.")).toBeVisible({ timeout: 20_000 });
      expect(gets()).toBeGreaterThanOrEqual(3);

      await page.getByRole("button", { name: "Turn off" }).click();
      await expect(page.getByRole("alertdialog")).toContainText("restarts for a moment");
      expect(posts).toHaveLength(1);
      await page.getByRole("alertdialog").getByRole("button", { name: "Yes, turn off" }).click();
      await expect(headline(page, "Web search is off.")).toBeVisible({ timeout: 20_000 });
      expect(posts.map((p) => p.path)).toEqual([
        "/api/v1/admin/web-search/enable",
        "/api/v1/admin/web-search/disable",
      ]);
      await noSidewaysScroll(page);
    });

    test("the household level line shows only when the server says members cannot search", async ({ page }) => {
      await installMocks(page, status("on", { household_level_allows: false }));
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/web-search");
      const line = page.getByTestId("web-search-level");
      await expect(line).toContainText("Members can't search yet");
      await expect(line.getByRole("link", { name: "Settings → Privacy" })).toHaveAttribute("href", "/settings/privacy");
      await noSidewaysScroll(page);
    });

    test("a failed start and an unwritten settings file are said in words", async ({ page }) => {
      await installMocks(
        page,
        status("start_failed", {
          failed_code: "timeout",
          config_written: false,
          turn_on: { available: true, block: null },
          turn_off: { available: true, block: null },
        }),
      );
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/web-search");
      await expect(headline(page, "Web search could not be turned on.")).toBeVisible();
      await expect(page.getByTestId("web-search-failed")).toBeVisible();
      await expect(page.getByTestId("web-search-config-unwritten")).toBeVisible();
      await expect(page.getByRole("button", { name: "Retry turn on" })).toBeVisible();
      await noSidewaysScroll(page);
    });
  });
}
