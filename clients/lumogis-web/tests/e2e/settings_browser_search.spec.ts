// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1210 — Settings → Lumogis in your browser, in a real browser at desktop and phone width:
// the page, the connection code, the download and accessibility.
//
// The whole API is MOCKED, sign-in included, so it needs no stack and no account: any server of the
// built app will do (`npm run build && npx vite preview --port 4173`, PLAYWRIGHT_BASE_URL). It
// does NOT claim that Core mints the key; orchestrator/tests/test_browser_keys.py does.

import { readFile } from "node:fs/promises";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const KEY = `lmcp_${"a2".repeat(22)}b`;
const USER = { id: "u1", email: "sam@home.lan", role: "user" };

const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });

const row = (id: string, label: string, lastUsed: string | null) => ({
  id,
  label,
  scopes: ["browser:read"],
  created_at: "2026-12-01T10:00:00Z",
  last_used_at: lastUsed,
  expires_at: "2027-12-01T10:00:00Z",
});

async function mockApi(page: Page): Promise<unknown[]> {
  const posted: unknown[] = [];
  const rows = [row("b1", "Family laptop", "2026-12-20T09:00:00Z")];
  await page.route("**/api/**", (r) => r.fulfill(json({}, 404)));
  await page.route("**/events**", (r) => r.fulfill(json({}, 404)));
  await page.route("**/api/v1/auth/refresh", (r) =>
    r.fulfill(json({ access_token: "mocked", token_type: "bearer", expires_in: 900, user: USER })),
  );
  await page.route("**/api/v1/auth/me", (r) => r.fulfill(json(USER)));
  await page.route("**/api/v1/me/onboarding", (r) =>
    r.fulfill(json({ completed_at: "2026-12-01T10:00:00Z", skipped_at: null, step: 0, version: 1 })),
  );
  await page.route("**/api/v1/me/shell", (r) =>
    r.fulfill(json({ can_act: false, pending_approvals: 0, voice_available: false, online_ai_allowed: false, web_search_available: false })),
  );
  await page.route("**/api/v1/me/mcp-tokens", (r) => {
    if (r.request().method() !== "POST") return r.fulfill(json(rows));
    posted.push(r.request().postDataJSON());
    rows.push(row("b2", "Desk computer", null));
    return r.fulfill(json({ plaintext: KEY, token: rows[1] }, 201));
  });
  return posted;
}

async function noViolations(page: Page): Promise<void> {
  const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(axe.violations).toEqual([]);
}

async function open(page: Page): Promise<void> {
  await page.goto("/settings/browser");
  await expect(page.getByRole("heading", { level: 1, name: "Lumogis in your browser" })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Family laptop")).toBeVisible();
}

const shot = async (page: Page, name: string): Promise<void> => {
  if (process.env.SHOTS_DIR) await page.screenshot({ path: `${process.env.SHOTS_DIR}/${name}.png`, fullPage: true });
};

test.use({
  deviceScaleFactor: 2,
  serviceWorkers: "block",
  // For a machine whose Chromium is not the one this @playwright/test downloads.
  ...(process.env.PLAYWRIGHT_CHROMIUM_PATH ? { launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH } } : {}),
});

test.describe("desktop 1280", () => {
  test.use({ viewport: { width: 1280, height: 1100 } });

  test("download, make a code, see the connected browsers", async ({ page }) => {
    const posted = await mockApi(page);
    await open(page);
    await noViolations(page);
    await shot(page, "settings-desktop");

    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("link", { name: "Download the extension" }).click(),
    ]);
    expect(download.suggestedFilename()).toBe("lumogis-browser-extension.zip");
    const zip = await readFile(await download.path());
    expect(zip.subarray(0, 2).toString()).toBe("PK");

    await page.getByLabel("Browser name").fill("Desk computer");
    await page.getByRole("button", { name: "Make a connection code" }).click();
    const dialog = page.getByRole("dialog", { name: "Your connection code" });
    await expect(dialog).toContainText("lumogis1.");
    await expect(dialog).toContainText("Paste this into the Lumogis panel.");
    expect(posted).toEqual([{ label: "Desk computer", scopes: ["browser:read"] }]);
    await noViolations(page);
    await shot(page, "settings-desktop-code");
  });
});

test.describe("phone 390", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    userAgent:
      "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Mobile/15E148 Safari/604.1",
  });

  test("says it needs a computer, keeps the list, and does not scroll sideways", async ({ page }) => {
    await mockApi(page);
    await open(page);
    await expect(page.getByText("This needs Chrome or Edge on a computer.", { exact: false })).toBeVisible();
    await expect(page.getByRole("link", { name: "Download the extension" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Actions for Family laptop" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
    await noViolations(page);
    await shot(page, "settings-phone");
    await page.getByRole("button", { name: "Actions for Family laptop" }).scrollIntoViewIfNeeded();
    await shot(page, "settings-phone-list");
  });
});
