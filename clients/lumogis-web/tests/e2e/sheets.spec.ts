// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1048 (item 11) — one sheet style. Every layer reachable on a fresh stack without a
// mailbox is opened at 390 px (touch) and checked for the sheet shape: a named close
// (Close; Cancel for an alertdialog), the grabber on bottom layers, the Close in the left
// third, a centred title, a bottom inside the VISIBLE viewport (`--lumogis-app-h`), and
// closing with Escape and with its close. At 1440 px the dialogs are centred with the X on
// the right and the alertdialogs have no X.
//
// Vacuous-test principle: layout and accessible names only; the conversations, the chat
// detail and `me/shell` are mocked. The primitives' contract is in sheetStyle.test.tsx;
// real-phone feel (the iOS keyboard) is the maintainer's manual proof. Needs a running stack and
// smoke credentials; the Invite member dialog needs an admin (LUMOGIS_E2E_EXPECT_ADMIN=1).

import { expect, test, type Locator, type Page } from "@playwright/test";

import { ensureOnboardingCompletedAt } from "./e2e-postgres";
import { dismissOnboardingIfPresent, hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage, smokeEmail } from "./smoke-auth";

const EXPECT_ADMIN = process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1";
const CHAT = "33333333-0000-4000-8000-000000000001";
const IPHONE_UA =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";

const ok = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

async function mock(page: Page): Promise<void> {
  const summary = {
    conversation_id: CHAT,
    title: "Roof quote",
    summary: "2400 euros",
    ended_at: new Date().toISOString(),
    scope: "personal",
    message_count: 2,
    is_owner: true,
    share_status: "personal",
    can_share: true,
    pinned: false,
  };
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (r) => {
    if (r.request().method() !== "GET") return r.continue();
    const household = new URL(r.request().url()).searchParams.get("section") === "household";
    return r.fulfill(ok({ conversations: household ? [] : [summary], next_cursor: null, pinned: [] }));
  });
  await page.route(new RegExp(`/api/v1/conversations/${CHAT}$`), (r) => {
    if (r.request().method() !== "GET") return r.continue();
    return r.fulfill(
      ok({
        ...summary,
        topics: [],
        entities: [],
        shared_summary: null,
        messages: [
          { message_id: "00000000-0000-4000-8000-000000000001", seq: 1, role: "user", content: "What does the roof quote say?", status: "complete", created_at: "2026-12-04T10:00:00Z", model: "m", rating: null },
          { message_id: "00000000-0000-4000-8000-000000000002", seq: 2, role: "assistant", content: "It says 2400 euros.", status: "complete", created_at: "2026-12-04T10:00:01Z", model: "m", rating: null },
        ],
      }),
    );
  });
  // Email on, so the phone's More tab exists.
  await page.route("**/api/v1/me/shell", async (route) => {
    const res = await route.fetch().catch(() => null);
    const real = res && res.ok() ? ((await res.json().catch(() => ({}))) as Record<string, unknown>) : {};
    await route.fulfill(ok({ ...real, email_connected: true, can_act: true, mailbox_count: 1 }));
  });
}

interface LayerCheck {
  alert?: boolean;
  bottom?: boolean;
}

async function checkPhoneLayer(page: Page, layer: Locator, opts: LayerCheck = {}): Promise<void> {
  await expect(layer).toBeVisible();
  // The X (a dialog's footer may have a "Close" button too); an alertdialog's Cancel.
  const close = opts.alert
    ? layer.getByRole("button", { name: "Cancel", exact: true })
    : layer.locator("[data-slot=sheet-close], [data-slot=dialog-close]");
  await expect(close).toBeVisible();
  const box = (await layer.boundingBox())!;
  if (!opts.alert) {
    const c = (await close.boundingBox())!;
    expect(c.x + c.width / 2).toBeLessThan(box.x + box.width / 3);
  }
  if (opts.bottom !== false) await expect(layer.locator("[data-slot=sheet-grabber]").first()).toBeVisible();
  const title = layer.getByRole("heading").first();
  if ((await title.count()) > 0 && opts.bottom !== false) {
    const t = (await title.boundingBox())!;
    expect(Math.abs(t.x + t.width / 2 - (box.x + box.width / 2))).toBeLessThanOrEqual(8);
  }
  // The keyboard case: the visible viewport is 500 px tall, 40 px down. The layer's bottom
  // must stay inside it.
  await page.evaluate(() => {
    document.documentElement.style.setProperty("--lumogis-app-h", "500px");
    document.documentElement.style.setProperty("--lumogis-app-top", "40px");
  });
  await expect.poll(async () => {
    const b = (await layer.boundingBox())!;
    return b.y + b.height;
  }).toBeLessThanOrEqual(541);
  await page.evaluate(() => {
    document.documentElement.style.removeProperty("--lumogis-app-h");
    document.documentElement.style.removeProperty("--lumogis-app-top");
  });
}

async function closesBothWays(page: Page, open: () => Promise<Locator>, closeName: string): Promise<void> {
  // Wait for each layer to open: the Add sheet opens a moment after the click resolves, so an
  // Escape sent at once reaches no layer and toHaveCount(0) passes before the sheet appears.
  let layer = await open();
  await expect(layer).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(layer).toHaveCount(0);
  layer = await open();
  await expect(layer).toBeVisible();
  await layer.getByRole("button", { name: closeName, exact: true }).first().click();
  await expect(layer).toHaveCount(0);
}

test.describe("one sheet style, phone 390 (touch)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
  test.setTimeout(180_000);

  test.beforeEach(async ({ page }) => {
    await mock(page);
    await loginWithSmokeCredentials(page);
  });

  test("More", async ({ page }) => {
    await page.goto("/chat");
    await dismissOnboardingIfPresent(page);
    const open = async () => {
      await page.locator(".lumogis-shell__bottom").getByRole("button", { name: /More/ }).click();
      return page.getByRole("dialog").last();
    };
    await checkPhoneLayer(page, await open());
    await page.keyboard.press("Escape");
    await closesBothWays(page, open, "Close");
  });

  test("Chats (a left drawer: no grabber)", async ({ page }) => {
    await page.goto("/chat");
    await dismissOnboardingIfPresent(page);
    const open = async () => {
      await page.getByRole("button", { name: "Chats" }).click();
      return page.getByRole("dialog", { name: "Chats" });
    };
    await checkPhoneLayer(page, await open(), { bottom: false });
    await page.keyboard.press("Escape");
    await closesBothWays(page, open, "Close");
  });

  test("Add", async ({ page }) => {
    await page.goto("/chat");
    await dismissOnboardingIfPresent(page);
    const open = async () => {
      await page.getByRole("button", { name: "Attach a file or photo" }).click();
      return page.getByRole("dialog", { name: "Add" });
    };
    await checkPhoneLayer(page, await open());
    await page.keyboard.press("Escape");
    await closesBothWays(page, open, "Close");
  });

  test("Share with household (a dialog as a bottom sheet)", async ({ page }) => {
    await page.goto(`/chat/${CHAT}`);
    await dismissOnboardingIfPresent(page);
    const open = async () => {
      await page.getByRole("button", { name: "Chat options", exact: true }).click();
      await page.getByRole("menuitem", { name: "Share with household" }).click();
      return page.getByRole("dialog", { name: "Share with household" });
    };
    await checkPhoneLayer(page, await open());
    await page.keyboard.press("Escape");
    await closesBothWays(page, open, "Close");
  });

  test("Delete chat (an alertdialog: Cancel, no X)", async ({ page }) => {
    await page.goto(`/chat/${CHAT}`);
    await dismissOnboardingIfPresent(page);
    const open = async () => {
      await page.getByRole("button", { name: "Chat options", exact: true }).click();
      await page.getByRole("menuitem", { name: "Delete chat" }).click();
      return page.getByRole("alertdialog");
    };
    const layer = await open();
    await checkPhoneLayer(page, layer, { alert: true });
    await expect(layer.getByRole("button", { name: "Close" })).toHaveCount(0);
    await page.keyboard.press("Escape");
    await closesBothWays(page, open, "Cancel");
  });

  test("Invite member (admin)", async ({ page }) => {
    test.skip(!EXPECT_ADMIN, "Needs an admin smoke account: set LUMOGIS_E2E_EXPECT_ADMIN=1.");
    await page.goto("/settings/members");
    // Opening it creates nothing: the link is made by a button inside.
    const open = async () => {
      await page.getByRole("button", { name: "Invite member" }).click();
      return page.getByRole("dialog", { name: "Invite member" });
    };
    await checkPhoneLayer(page, await open());
    await page.keyboard.press("Escape");
    await closesBothWays(page, open, "Close");
  });
});

test.describe("one sheet style: the iPhone install sheet", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("has the sheet shape and its Close is Not now", async ({ browser, baseURL }) => {
    const context = await browser.newContext({
      baseURL,
      viewport: { width: 390, height: 844 },
      userAgent: IPHONE_UA,
      hasTouch: true,
      isMobile: true,
    });
    const page = await context.newPage();
    try {
      ensureOnboardingCompletedAt(smokeEmail);
      await loginWithSmokeCredentials(page);
      await page.evaluate(() => localStorage.removeItem("lumogis:install-sheet"));
      await page.reload();
      const sheet = page.getByTestId("lumogis-ios-install-sheet");
      try {
        await expect(sheet).toBeVisible({ timeout: 8_000 });
      } catch {
        test.skip(true, "the sheet gave way to the secure-address notice on this stack (R10)");
      }
      await checkPhoneLayer(page, sheet);
      await sheet.getByRole("button", { name: "Close", exact: true }).click();
      await expect(sheet).toHaveCount(0);
      expect(await page.evaluate(() => localStorage.getItem("lumogis:install-sheet"))).toContain("snoozedUntil");
    } finally {
      await context.close();
    }
  });
});

test.describe("one sheet style, desktop 1440", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await mock(page);
    await loginWithSmokeCredentials(page);
    await page.goto(`/chat/${CHAT}`);
    await dismissOnboardingIfPresent(page);
  });

  test("a dialog is centred with its X on the right", async ({ page }) => {
    await page.getByRole("button", { name: "Chat options", exact: true }).click();
    await page.getByRole("menuitem", { name: "Share with household" }).click();
    const dialog = page.getByRole("dialog", { name: "Share with household" });
    const box = (await dialog.boundingBox())!;
    const vp = page.viewportSize()!;
    expect(Math.abs(box.x + box.width / 2 - vp.width / 2)).toBeLessThanOrEqual(8);
    const x = (await dialog.getByRole("button", { name: "Close", exact: true }).first().boundingBox())!;
    expect(x.x).toBeGreaterThan(box.x + (box.width * 2) / 3);
  });

  test("an alertdialog is centred, has no X and is the top layer", async ({ page }) => {
    await page.getByRole("button", { name: "Chat options", exact: true }).click();
    await page.getByRole("menuitem", { name: "Delete chat" }).click();
    const alert = page.getByRole("alertdialog");
    await expect(alert).toBeVisible();
    await expect(alert.getByRole("button", { name: "Close" })).toHaveCount(0);
    const box = (await alert.boundingBox())!;
    expect(Math.abs(box.x + box.width / 2 - page.viewportSize()!.width / 2)).toBeLessThanOrEqual(8);
    // Nested layers stack by DOM order: the top layer at the alert's centre is the alert.
    const onTop = await page.evaluate(
      ([x, y]) => document.elementFromPoint(x!, y!)?.closest("[role=alertdialog]") !== null,
      [box.x + box.width / 2, box.y + box.height / 2],
    );
    expect(onTop).toBe(true);
  });
});
