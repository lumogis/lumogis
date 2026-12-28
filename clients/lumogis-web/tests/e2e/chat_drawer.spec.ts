// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1048 — items 7, 8, 10 and 12 (drawer): the tidy chat list, one desktop sidebar, the
// Add sheet and the drawer, at 1440 px and 390 px.
//
// Vacuous-test principle: this spec asserts client layout and accessible names only, never
// server logic. `GET /api/v1/conversations` is mocked per section (the own/household split
// and `shared_by` are proven by pytest on real Postgres), so a member's household section
// can only hold what the household response returns. Real-phone feel is the maintainer's manual proof.
//
// Needs a running stack and smoke credentials (LUMOGIS_WEB_SMOKE_EMAIL / _PASSWORD).

import { expect, test, type Page, type Route } from "@playwright/test";

import { expectNoPageHorizontalOverflow } from "./layout";
import { dismissOnboardingIfPresent, hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import { TOUCH_TARGET_ASSERTED, touchTargetProblems } from "./sweep";

const NOW = new Date().toISOString();
const row = (id: string, over: Record<string, unknown> = {}) => ({
  conversation_id: id,
  title: `Chat ${id.slice(0, 4)}`,
  summary: "",
  ended_at: NOW,
  scope: "personal",
  message_count: 2,
  is_owner: true,
  share_status: "personal",
  can_share: true,
  pinned: false,
  ...over,
});
const OWN = [
  row("11111111-0000-4000-8000-000000000001", { title: "Roof quote", summary: "Roof quote" }),
  row("11111111-0000-4000-8000-000000000002", { title: "Garden plan", summary: "Tomatoes along the south fence" }),
  row("11111111-0000-4000-8000-000000000003", {
    title: "A very long chat title about the household insurance renewal and the boiler service paperwork",
  }),
];
const HOUSEHOLD = [
  row("22222222-0000-4000-8000-000000000001", {
    title: "Holiday plans",
    scope: "shared",
    is_owner: false,
    share_status: "shared",
    can_share: false,
    shared_by: "Anna",
  }),
  row("22222222-0000-4000-8000-000000000002", {
    title: "Recipes",
    scope: "system",
    is_owner: false,
    share_status: "shared",
    can_share: false,
    shared_by: null,
  }),
];

async function mockLists(page: Page): Promise<void> {
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (r: Route) => {
    if (r.request().method() !== "GET") return r.continue();
    const section = new URL(r.request().url()).searchParams.get("section");
    const conversations = section === "household" ? HOUSEHOLD : section === "mine" ? OWN : [...OWN, ...HOUSEHOLD];
    return r.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ conversations, next_cursor: null, pinned: [] }),
    });
  });
}

async function openChat(page: Page): Promise<void> {
  await mockLists(page);
  await loginWithSmokeCredentials(page);
  await page.goto("/chat");
  await dismissOnboardingIfPresent(page);
  await expect(page.getByRole("region", { name: "Chat", exact: true })).toBeVisible();
}

test.describe("chat list, desktop 1440", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 1440, height: 900 } });

  test("one sidebar holds the navigation and the chats; own chats first, then the household's", async ({ page }) => {
    await openChat(page);
    const nav = page.getByRole("navigation", { name: "Primary navigation" });
    const list = nav.getByTestId("sidebar-chats").getByTestId("conversation-sidebar");
    await expect(list).toBeVisible();
    await expect(page.getByRole("complementary", { name: "Conversations" })).toHaveCount(0);

    const household = list.getByTestId("household-chats");
    await expect(household.getByRole("heading", { name: "Shared with the household" })).toBeVisible();
    await expect(household.getByText("Shared by Anna")).toBeVisible();
    await expect(household.getByText("Shared with your household")).toBeVisible();
    // Headings in order: the date group, then the household section.
    const today = list.getByText("Today", { exact: true });
    const [todayBox, householdBox] = [await today.boundingBox(), await household.boundingBox()];
    expect(todayBox!.y).toBeLessThan(householdBox!.y);
    // The row whose summary repeats its title shows one line.
    await expect(list.getByRole("button", { name: "Roof quote", exact: true })).toBeVisible();
    // The chat title pill is in the header; an empty chat is centred in the chat region.
    await expect(page.getByRole("region", { name: "Chat", exact: true }).getByText("New chat").first()).toBeVisible();
    const home = page.getByTestId("chat-home");
    if ((await home.count()) > 0) {
      const [h, region] = [await home.boundingBox(), await page.getByRole("region", { name: "Chat", exact: true }).boundingBox()];
      const centre = (b: { y: number; height: number }) => b.y + b.height / 2;
      expect(Math.abs(centre(h!) - centre(region!))).toBeLessThanOrEqual(region!.height * 0.1);
    }
    await expect(page.getByRole("button", { name: "Chats", exact: true })).toHaveCount(0);
    await expectNoPageHorizontalOverflow(page);
  });

  test("with the sidebar collapsed the Chats button appears and opens the drawer", async ({ page }) => {
    await openChat(page);
    await page.getByRole("button", { name: "Collapse sidebar" }).click();
    await page.getByRole("button", { name: "Chats", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "Chats" }).getByTestId("conversation-sidebar")).toBeVisible();
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Expand sidebar" }).click();
  });

  test("resizing 390 → 1440 → 390 keeps exactly one visible list", async ({ page }) => {
    await openChat(page);
    const visibleLists = () => page.getByTestId("conversation-sidebar").filter({ visible: true });
    await expect(visibleLists()).toHaveCount(1);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(visibleLists()).toHaveCount(0);
    await page.getByRole("button", { name: "Chats", exact: true }).click();
    await expect(visibleLists()).toHaveCount(1);
    await page.setViewportSize({ width: 1440, height: 900 });
    // The drawer closes when the list moves into the sidebar.
    await expect(page.getByRole("dialog", { name: "Chats" })).toHaveCount(0);
    await expect(visibleLists()).toHaveCount(1);
    await expect(page.getByTestId("sidebar-chats").getByTestId("conversation-sidebar")).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(visibleLists()).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Chats", exact: true })).toBeVisible();
  });
});

test.describe("chat drawer, phone 390", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("Chats opens the drawer: Close left, Search chats right, the New chat pill at the bottom", async ({ page }) => {
    await openChat(page);
    await page.getByRole("button", { name: "Chats", exact: true }).click();
    const drawer = page.getByRole("dialog", { name: "Chats" });
    const close = drawer.getByRole("button", { name: "Close" });
    const search = drawer.getByRole("button", { name: "Search chats" });
    const title = drawer.getByRole("heading", { name: "Chats" }).first();
    const [c, s, t] = [await close.boundingBox(), await search.boundingBox(), await title.boundingBox()];
    expect(c!.x).toBeLessThan(t!.x);
    expect(s!.x).toBeGreaterThan(t!.x);
    const pill = drawer.getByRole("button", { name: "New chat" });
    const account = drawer.getByRole("link", { name: "Your account" });
    await expect(pill).toBeVisible();
    await expect(account).toBeVisible();
    const box = await drawer.boundingBox();
    expect((await pill.boundingBox())!.y).toBeGreaterThan(box!.y + box!.height / 2);
    await expect(drawer.getByTestId("household-chats").getByRole("heading", { name: "Shared with the household" })).toBeVisible();
    expect(await touchTargetProblems(page, TOUCH_TARGET_ASSERTED)).toEqual([]);
    await expectNoPageHorizontalOverflow(page);
    await search.click();
    await expect(page.getByRole("searchbox", { name: "Words to find in your chats" })).toBeVisible();
    await expect(page).toHaveURL(/\/chat/);
  });

  test("a row has one Chat options button, so own titles are not cut short; its sheet holds the row actions", async ({ page }) => {
    await openChat(page);
    await page.getByRole("button", { name: "Chats", exact: true }).click();
    const drawer = page.getByRole("dialog", { name: "Chats" });
    const roof = drawer.locator(`[data-conversation-id="${OWN[0]!.conversation_id}"]`);
    // The mouse "⋯" (Actions) is hidden on touch; only Chat options is there (a household row has none).
    await expect(roof.getByRole("button", { name: "Actions for Roof quote" })).toHaveCount(0);
    const options = roof.getByRole("button", { name: "Chat options for Roof quote" });
    await expect(options).toBeVisible();
    await expect(drawer.getByTestId("household-chats").getByRole("button", { name: /^Chat options for/ })).toHaveCount(0);
    // "Roof quote" fits: its title line is not truncated (it was "Roo…" beside four buttons).
    const title = roof.getByRole("button", { name: "Roof quote" }).locator("span.truncate").first();
    expect(await title.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    expect(await touchTargetProblems(page, TOUCH_TARGET_ASSERTED)).toEqual([]);

    await options.click();
    const sheet = page.getByRole("dialog", { name: "Roof quote" });
    for (const name of ["Share with household", "Rename", "Pin", "Delete chat", "Close"]) {
      await expect(sheet.getByRole("button", { name })).toBeVisible();
    }
    expect(await touchTargetProblems(page, TOUCH_TARGET_ASSERTED)).toEqual([]);
    // Rename keeps the inline title box, with focus, after the sheet has gone.
    await sheet.getByRole("button", { name: "Rename" }).click();
    await expect(sheet).toHaveCount(0);
    const box = drawer.getByRole("textbox", { name: "Chat title" });
    await expect(box).toBeFocused();
    await page.waitForTimeout(300);
    await expect(box).toBeFocused();
    await expect(box).toHaveValue("Roof quote");
    await page.keyboard.press("Escape");
    await expect(box).toHaveCount(0);
    await expect(drawer).toBeVisible();
  });

  test("+ opens the Add sheet with Camera, Photos, Files and a Close; a file still attaches", async ({ page }) => {
    await openChat(page);
    await page.getByRole("button", { name: "Attach a file or photo" }).click();
    const sheet = page.getByRole("dialog", { name: "Add" });
    for (const name of ["Camera", "Photos", "Files", "Close"]) {
      await expect(sheet.getByRole("button", { name })).toBeVisible();
    }
    await sheet.getByRole("button", { name: "Close" }).click();
    await expect(sheet).toHaveCount(0);
    await page.getByTestId("chat-attach-input").setInputFiles({
      name: "note.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("A note for the chat."),
    });
    await expect(page.getByText("note.txt").first()).toBeVisible();
  });
});
