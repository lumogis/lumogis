// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-908 — Settings → Apps → Home Assistant: an admin reaches the page, saves an address and
// a token, and after a reload sees the address and an empty token field; the phone layout does
// not scroll sideways. Save never contacts Home Assistant (only Test does), and the spec saves
// an RFC 1918 IP literal, so it runs on the e2e stack with no Home Assistant behind it.
//
// Hybrid: smoke login on a live stack + `page.route` mocks for /api/v1/admin/house.
//
// Run (see `make web-e2e-prove`):
//   export LUMOGIS_WEB_SMOKE_EMAIL=...  LUMOGIS_WEB_SMOKE_PASSWORD='...'  # >= 12 chars
//   export LUMOGIS_E2E_EXPECT_ADMIN=1
//   npx playwright test tests/e2e/admin_home_assistant.spec.ts --project=chromium-smoke-shared-user
//
// NOT covered here, on purpose (vacuous-test principle: do not assert server-computed logic
// through the browser): what a Test connection answers (the server computes every verdict:
// test_admin_house_routes.py), what the house tools return (test_house_*.py), the certificate
// pin against a real Frigate, and a member being refused (the same route guard as every admin
// page: tests/features/settings/settingsNav.test.ts and test_admin_house_routes.py). A member
// not seeing the row is the nav's audience rule, proven in Vitest.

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

const ADDRESS = "http://10.0.0.5:8123";

const FRIGATE_OFF = {
  configured: false,
  enabled: false,
  base_url: null,
  signs_in: false,
  certificate_pinned: false,
  fingerprint_sha256: null,
  excluded_cameras: [] as string[],
  needs_attention: false,
  updated_at: null,
};

function house(configured: boolean) {
  return {
    home_assistant: {
      configured,
      enabled: configured,
      base_url: configured ? ADDRESS : null,
      updated_at: null,
      updated_by: null,
    },
    frigate: FRIGATE_OFF,
    speech: { enabled: false, state: null, assistant: null, language: null },
  };
}

async function installMocks(page: Page): Promise<{ puts: unknown[] }> {
  const puts: unknown[] = [];
  let saved = false;
  // Once Home Assistant is saved, the page also shows its Speakers part, which asks three more
  // addresses under the same path (LUM-907).
  const speakers: Record<string, unknown> = {
    "speaker-tokens": [],
    "speaker-settings": { operate_mode: "DO", off_limits_entities: [], always_off_limits: [] },
    speakers: [],
  };
  await page.route("**/api/v1/admin/house**", async (route) => {
    const req = route.request();
    const part = new URL(req.url()).pathname.split("/").pop() ?? "";
    if (part in speakers) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(speakers[part]) });
      return;
    }
    if (req.method() === "PUT") {
      puts.push(req.postDataJSON());
      saved = true;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(house(saved)) });
  });
  return { puts };
}

async function noSidewaysScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-908 admin Home Assistant (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
    test.skip(!!expectAdmin, expectAdmin);

    test("saves an address and token; after a reload the address is there and the token field is empty", async ({ page }) => {
      const { puts } = await installMocks(page);
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/home-assistant");
      await expect(page.getByRole("heading", { level: 1, name: "Home Assistant" })).toBeVisible();

      await page.locator("#house-ha-url").fill(ADDRESS);
      await page.locator("#house-ha-token").fill("t".repeat(40));
      await page.getByTestId("house-ha-save").click();
      await expect.poll(() => puts.length).toBe(1);
      expect(puts[0]).toEqual({ base_url: ADDRESS, token: "t".repeat(40) });

      await page.reload();
      await expect(page.locator("#house-ha-url")).toHaveValue(ADDRESS);
      await expect(page.locator("#house-ha-token")).toHaveValue("");
      await expect(page.getByRole("heading", { name: "Speakers", exact: true })).toBeVisible();
      await noSidewaysScroll(page);
    });

    test("the Apps page lists Home Assistant and links to its page", async ({ page }) => {
      await installMocks(page);
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/apps");
      const row = page.getByTestId("app-part-home_assistant");
      await expect(row).toContainText("Home Assistant");
      await row.getByTestId("settings-apps-action").click();
      await expect(page).toHaveURL(/\/settings\/home-assistant$/);
      await noSidewaysScroll(page);
    });
  });
}
