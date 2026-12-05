// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1048 (item 9, and Later 2) — the page sweep at 1440 px (admin) and as a member at
// 390 px and 1440 px, with /search showing (mocked) results, plus the Settings index values,
// the Look and feel preview cards and the Settings subpage header on a phone.
//
// The written checklist (also in the LUM-1048 plan):
//  1. One spacing scale: gaps and padding from Tailwind's 4 px scale; no arbitrary px in page
//     bodies except documented touch sizes (44px).
//  2. One type scale: page titles PageHeader (text-2xl); section titles text-base/text-lg;
//     body text-sm; captions text-xs; no other sizes in page bodies.
//  3. One button style per role: main default; secondary outline/ghost; destructive
//     destructive or ghost + text-destructive; icon-only buttons have an accessible name.
//  4. Touch targets: at 390 px with a coarse pointer, every button, tab, menu item and row
//     link is at least 44 × 44 px.
//  5. No cut-off key text: an h1, a Settings row title or a button label is never truncated;
//     long user data may truncate with the full text in `title` or the accessible name.
//  6. No sideways scroll, and no text box under 16 px.
//
// ASSERTED: overflow, the 16 px rule, axe, an h1, and touch targets on the surfaces LUM-1048
// builds (sweep.ts TOUCH_TARGET_ASSERTED). REPORTED (test annotations, not failures): touch
// targets and the type scale everywhere else — the ratchet note is in sweep.ts.
//
// Vacuous-test principle: client layout only; data routes and the Settings inputs are
// mocked. The member sweep MUST run in CI (web-e2e.yml sets DEMO_MEMBER_*): its skip is not
// on the skip allowlist. Locally without member creds it skips and is not evidence.

import { expect, test, type Page } from "@playwright/test";

import { mockPhoneData } from "./phoneFixtures";
import { PHONE_MEMBER_SLUGS, PHONE_ROUTES, PHONE_SETTINGS_SLUGS, PHONE_SETTINGS_TITLES } from "./phonePages";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import {
  sweep,
  TOUCH_TARGET_ASSERTED,
  TOUCH_TARGET_REPORTED,
  touchTargetProblems,
  typeScaleReport,
  type Visit,
} from "./sweep";
import { hasTwoUserCreds, loginAs, memberCreds, twoUserCredsSkipMessage } from "./two-user-auth";

const EXPECT_ADMIN = process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1";
const withData = new Set(["/approvals", "/entities", "/documents", "/capture"]);
const tabs: Record<string, string> = { "/capture": "Inbox" };
const mainRoutes = (routes: readonly string[]): Visit[] =>
  routes.map((url) => ({ url, data: withData.has(url), tab: tabs[url], search: url === "/search" ? "phone" : undefined }));

async function report(page: Page, urls: string[]): Promise<void> {
  const lines: string[] = [];
  for (const url of urls) {
    await page.goto(url);
    await expect(page.locator("#lumogis-main h1").first()).toBeVisible({ timeout: 20_000 });
    for (const l of await touchTargetProblems(page, TOUCH_TARGET_REPORTED)) lines.push(`${url}: ${l}`);
    for (const l of await typeScaleReport(page)) lines.push(`${url}: ${l}`);
  }
  test.info().annotations.push({ type: "reported (not asserted)", description: lines.join("\n") || "none" });
}

test.describe("page sweep, admin at 1440 × 900", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!EXPECT_ADMIN, "Needs an admin smoke account: set LUMOGIS_E2E_EXPECT_ADMIN=1.");
  test.use({ viewport: { width: 1440, height: 900 } });
  test.setTimeout(300_000);

  test.beforeEach(async ({ page }) => {
    await mockPhoneData(page);
    await loginWithSmokeCredentials(page);
  });

  test("main routes, /search with results", async ({ page }) => {
    await sweep(page, mainRoutes(PHONE_ROUTES), false);
  });

  test("every Settings page and the Household views", async ({ page }) => {
    await sweep(
      page,
      PHONE_SETTINGS_SLUGS.map((s) => ({ url: `/settings/${s}`, title: PHONE_SETTINGS_TITLES[s] })),
      false,
    );
  });

  test("reported: touch targets and the type scale (not asserted)", async ({ page }) => {
    await report(page, ["/chat", "/search", "/documents", "/settings"]);
  });
});

test.describe("page sweep, member", () => {
  test.skip(!hasTwoUserCreds, twoUserCredsSkipMessage);
  test.setTimeout(300_000);

  for (const vp of [
    { name: "390 (touch)", viewport: { width: 390, height: 844 }, hasTouch: true },
    { name: "1440", viewport: { width: 1440, height: 900 }, hasTouch: false },
  ]) {
    test.describe(vp.name, () => {
      test.use({ viewport: vp.viewport, hasTouch: vp.hasTouch });

      test.beforeEach(async ({ page }) => {
        await mockPhoneData(page);
        await loginAs(page, memberCreds.email, memberCreds.password);
      });

      test("main pages, /search with results, and every Settings page a member sees", async ({ page }) => {
        await sweep(
          page,
          [
            ...mainRoutes(["/chat", "/search", "/documents", "/capture", "/settings"]),
            ...PHONE_MEMBER_SLUGS.map((s) => ({ url: `/settings/${s}`, title: PHONE_SETTINGS_TITLES[s] })),
          ],
          vp.hasTouch,
        );
        await page.goto("/settings");
        const home = page.getByTestId("settings-home");
        await expect(home).toBeVisible();
        await expect(home.getByRole("link", { name: /^Apps/ })).toHaveCount(0);
        await expect(home.getByRole("link", { name: /^Members and invites/ })).toHaveCount(0);
      });
    });
  }
});

/** me/shell and the models list as the Settings index reads them (mocked). */
async function mockSettingsInputs(page: Page, shell: Record<string, unknown>): Promise<void> {
  await page.route("**/api/v1/me/shell", async (route) => {
    const res = await route.fetch().catch(() => null);
    const real = res && res.ok() ? ((await res.json().catch(() => ({}))) as Record<string, unknown>) : {};
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...real, ...shell }) });
  });
  await page.route("**/api/v1/models", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        models: [{ id: "llama3.2", label: "Llama 3.2", enabled: true, is_local: true }],
        default_model_id: "llama3.2",
      }),
    }),
  );
  await page.route("**/api/v1/me/connector-credentials", (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) })
      : route.continue(),
  );
}

for (const vp of [
  { name: "390", viewport: { width: 390, height: 844 }, hasTouch: true },
  { name: "1440", viewport: { width: 1440, height: 900 }, hasTouch: false },
]) {
  test.describe(`Settings index values at ${vp.name}`, () => {
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
    test.use({ viewport: vp.viewport, hasTouch: vp.hasTouch });

    test("rows show their values; Sign out is the last thing, in red", async ({ page }) => {
      await mockSettingsInputs(page, { online_ai_allowed: false, email_connected: true, mailbox_count: 2 });
      await page.addInitScript(() => localStorage.removeItem("lumogis-theme"));
      await loginWithSmokeCredentials(page);
      await page.goto("/settings");
      const home = page.getByTestId("settings-home");
      await expect(home.getByRole("link", { name: "AI models, Llama 3.2 · at home only" })).toBeVisible();
      await expect(home.getByRole("link", { name: "Look and feel, System" })).toBeVisible();
      await expect(home.getByRole("link", { name: "Email, 2 mailboxes" })).toBeVisible();
      await expect(home.getByRole("link", { name: "Connected services, None yet · Add" })).toBeVisible();
      const last = home.getByRole("button").last();
      await expect(last).toHaveAccessibleName("Sign out");
      await expect(last).toHaveClass(/text-destructive/);
      if (vp.hasTouch) expect(await touchTargetProblems(page, TOUCH_TARGET_ASSERTED)).toEqual([]);
    });

    test("Email is an Add row before a mailbox is set up", async ({ page }) => {
      await mockSettingsInputs(page, { email_connected: false, mailbox_count: 0 });
      await loginWithSmokeCredentials(page);
      await page.goto("/settings");
      const row = page.getByTestId("settings-home").getByRole("link", { name: "Email · Add your mailbox" });
      await expect(row).toBeVisible();
      await expect(row.getByText("Add", { exact: true })).toBeVisible();
    });
  });
}

test.describe("Look and feel, and the Settings subpage header", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("three preview cards; choosing Dark applies it", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/appearance");
    const group = page.getByRole("radiogroup", { name: "Theme" });
    await expect(group.getByRole("radio")).toHaveCount(3);
    await group.getByRole("radio", { name: "Dark" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await group.getByRole("radio", { name: "System" }).click();
  });

  test("390: /settings/profile has the round Settings back link left of a centred h1", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/profile");
    // The phone tab bar has a "Settings" link too.
    const back = page.getByTestId("settings-layout").getByRole("link", { name: "Settings", exact: true });
    const h1 = page.locator("#lumogis-main h1").first();
    await expect(back).toBeVisible();
    await expect(h1).toBeVisible();
    const [b, h, main] = [await back.boundingBox(), await h1.boundingBox(), await page.locator("[data-settings-subpage]").boundingBox()];
    expect(b!.x + b!.width).toBeLessThanOrEqual(h!.x + 1);
    expect(Math.abs(h!.x + h!.width / 2 - (main!.x + main!.width / 2))).toBeLessThanOrEqual(24);
    expect(Math.abs(b!.y + b!.height / 2 - (h!.y + h!.height / 2))).toBeLessThanOrEqual(12);
  });
});
