// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1049 — searching your chats: the Chats group on the Search page, the chat list's search
// field (sidebar at 1440, drawer at 390) and opening a result at its message.
//
// Vacuous-test principle: this spec asserts layout, accessible names and navigation only.
// Matching, isolation and ordering are server logic proven by the real-Postgres pytest
// (`test_chat_search_live.py`), so `GET /api/v1/conversations/search` is mocked here.
//
// Needs a running stack and smoke credentials (LUMOGIS_WEB_SMOKE_EMAIL / _PASSWORD).

import { expect, test, type Page, type Route } from "@playwright/test";

import { expectNoPageHorizontalOverflow } from "./layout";
import { dismissOnboardingIfPresent, hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import { TOUCH_TARGET_ASSERTED, touchTargetProblems } from "./sweep";

const NOW = new Date().toISOString();
const CHAT_ID = "11111111-0000-4000-8000-000000000001";
const FAR_ID = "11111111-0000-4000-8000-000000000002";
const HOUSE_ID = "22222222-0000-4000-8000-000000000001";
const mid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const summary = (id: string, title: string, over: Record<string, unknown> = {}) => ({
  conversation_id: id,
  title,
  summary: "",
  ended_at: NOW,
  scope: "personal",
  message_count: 40,
  is_owner: true,
  share_status: "personal",
  can_share: true,
  pinned: false,
  ...over,
});
const hit = (id: string, title: string, match: Record<string, unknown>, over: Record<string, unknown> = {}) => ({
  ...summary(id, title, over),
  match: { field: "message", message_id: mid(20), role: "assistant", snippet: "…the roofer said the quote is £4,200…", highlights: [{ start: 5, end: 11 }], in_other_version: false, ...match },
});
const RESULTS = [
  hit(CHAT_ID, "Roof quote", {}),
  hit(HOUSE_ID, "Holiday plans", { field: "summary", message_id: null, role: null, snippet: "holiday plans for August", highlights: [{ start: 0, end: 7 }] }, { scope: "shared", is_owner: false, share_status: "shared", shared_by: "Anna" }),
];

function detail(id: string, ids: string[]) {
  return {
    conversation_id: id, title: "Roof quote", summary: "", topics: [], entities: [], ended_at: NOW, scope: "personal",
    model: null, read_only: false, pinned: false, share_status: "personal", is_owner: true, can_share: true,
    messages: ids.map((m, i) => ({
      message_id: m, seq: i + 1, role: i % 2 === 0 ? "user" : "assistant", content: `Message number ${i + 1} ${"lorem ipsum ".repeat(12)}`,
      status: "complete", created_at: NOW, model: null, source_refs: null,
    })),
  };
}

async function mocks(page: Page, opts: { missingFromPath?: boolean; branch?: string[] } = {}): Promise<void> {
  await page.route(/\/api\/v1\/conversations\/search/, (r: Route) =>
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ results: RESULTS, next_cursor: null }) }),
  );
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (r: Route) =>
    r.request().method() !== "GET"
      ? r.continue()
      : r.fulfill({
          status: 200, contentType: "application/json",
          body: JSON.stringify({ conversations: [summary(CHAT_ID, "Roof quote"), summary(FAR_ID, "Garden plan")], next_cursor: null, pinned: [] }),
        }),
  );
  const ids = Array.from({ length: 40 }, (_, i) => mid(i + 1));
  await page.route(new RegExp(`/api/v1/conversations/(${CHAT_ID}|${FAR_ID})(\\?.*)?$`), (r: Route) => {
    if (r.request().method() !== "GET") return r.continue();
    const id = r.request().url().includes(FAR_ID) ? FAR_ID : CHAT_ID;
    const path = opts.missingFromPath && id === CHAT_ID && !opts.branch?.length ? ids.filter((m) => m !== mid(20)) : ids;
    return r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(detail(id, path)) });
  });
  await page.route(new RegExp(`/api/v1/conversations/${CHAT_ID}/branch`), (r: Route) => {
    opts.branch?.push("posted");
    return r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(detail(CHAT_ID, ids)) });
  });
}

async function openChat(page: Page, path = "/chat"): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto(path);
  await dismissOnboardingIfPresent(page);
  await expect(page.getByRole("region", { name: "Chat", exact: true })).toBeVisible();
}

test.describe("chat search, desktop 1440", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 1440, height: 900 } });

  test("P1 the Search page Chats group shows marked matches; Show all in chats opens the list search filled", async ({ page }) => {
    await mocks(page);
    await loginWithSmokeCredentials(page);
    await page.goto("/search");
    await page.getByPlaceholder("Search documents, chats, notes and more…").fill("roofer");
    const group = page.getByRole("region", { name: "Chat results" });
    await expect(group.getByRole("heading", { name: "Chats" })).toBeVisible();
    await expect(group.locator("mark").first()).toBeVisible();
    await expect(group.getByText("Shared by Anna")).toBeVisible();
    await group.getByRole("link", { name: "Show all in chats" }).click();
    await expect(page).toHaveURL(/\/chat/);
    await expect(page.getByRole("searchbox", { name: "Words to find in your chats" })).toHaveValue("roofer");
  });

  test("P3 the sidebar's Search chats button opens the field and shows results", async ({ page }) => {
    await mocks(page);
    await openChat(page);
    await page.getByTestId("sidebar-chats").getByRole("button", { name: "Search chats" }).click();
    const field = page.getByRole("searchbox", { name: "Words to find in your chats" });
    await field.fill("roofer");
    await expect(page.getByRole("list", { name: "Matching chats" }).getByRole("button")).toHaveCount(2);
    await field.press("Escape");
    await expect(field).toHaveValue("");
    await field.press("Escape");
    await expect(field).toHaveCount(0);
  });

  test("P4 a result opens the chat at the matching message, then the next chat opens at its newest message", async ({ page }) => {
    await mocks(page);
    await openChat(page);
    await page.getByTestId("sidebar-chats").getByRole("button", { name: "Search chats" }).click();
    await page.getByRole("searchbox", { name: "Words to find in your chats" }).fill("roofer");
    await page.getByRole("list", { name: "Matching chats" }).getByRole("button", { name: /Roof quote/ }).click();
    const found = page.locator(`[data-message-id="${mid(20)}"]`);
    await expect(found).toBeInViewport();
    await expect(found).toHaveAttribute("data-found", "true");
    await expect(page).toHaveURL(new RegExp(`/chat/${CHAT_ID}$`));
    await page.getByRole("searchbox", { name: "Words to find in your chats" }).press("Escape");
    await page.getByRole("searchbox", { name: "Words to find in your chats" }).press("Escape");
    // LUM-1095: the row's "⋯" sits beside the title, so a click at its centre opens the chat.
    await page.getByTestId("sidebar-chats").getByRole("button", { name: "Garden plan", exact: true }).first().click();
    await expect(page.locator(`[data-message-id="${mid(40)}"]`)).toBeInViewport();
  });

  test("P5 a match in another version shows the line; Show that version posts the switch", async ({ page }) => {
    const branch: string[] = [];
    await mocks(page, { missingFromPath: true, branch });
    await openChat(page, `/chat/${CHAT_ID}?m=${mid(20)}`);
    const line = page.getByTestId("other-version-line");
    await expect(line).toContainText("The match is in another version of this message.");
    await line.getByRole("button", { name: "Show that version" }).click();
    await expect.poll(() => branch.length).toBe(1);
    await expect(page.locator(`[data-message-id="${mid(20)}"]`)).toBeInViewport();
  });

  test("P6 a household result says who shared it and opens the chat without a message anchor", async ({ page }) => {
    await mocks(page);
    await page.route(new RegExp(`/api/v1/conversations/${HOUSE_ID}`), (r: Route) =>
      r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...detail(HOUSE_ID, []), read_only: true, is_owner: false, share_status: "shared", summary: "holiday plans" }) }),
    );
    await openChat(page);
    await page.getByTestId("sidebar-chats").getByRole("button", { name: "Search chats" }).click();
    await page.getByRole("searchbox", { name: "Words to find in your chats" }).fill("holiday");
    const row = page.getByRole("list", { name: "Matching chats" }).getByRole("button", { name: /Holiday plans/ });
    await expect(row).toContainText("Shared by Anna");
    await row.click();
    await expect(page).toHaveURL(new RegExp(`/chat/${HOUSE_ID}$`));
  });
});

test.describe("chat search, phone 390", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("P2 the drawer's Search chats button opens the field; Escape clears then closes; the drawer stays", async ({ page }) => {
    await mocks(page);
    await openChat(page);
    await page.getByRole("button", { name: "Chats" }).click();
    const drawer = page.getByRole("dialog", { name: "Chats" });
    await drawer.getByRole("button", { name: "Search chats" }).click();
    const field = drawer.getByRole("searchbox", { name: "Words to find in your chats" });
    await field.fill("roofer");
    await expect(drawer.getByRole("list", { name: "Matching chats" }).getByRole("button")).toHaveCount(2);
    await field.press("Escape");
    await expect(field).toHaveValue("");
    await field.press("Escape");
    await expect(field).toHaveCount(0);
    await expect(drawer).toBeVisible();
  });

  test("P7 no horizontal overflow and big enough touch targets for the field, buttons and rows", async ({ page }) => {
    await mocks(page);
    await openChat(page);
    await page.getByRole("button", { name: "Chats" }).click();
    const drawer = page.getByRole("dialog", { name: "Chats" });
    await drawer.getByRole("button", { name: "Search chats" }).click();
    await drawer.getByRole("searchbox", { name: "Words to find in your chats" }).fill("roofer");
    await expect(drawer.getByRole("list", { name: "Matching chats" })).toBeVisible();
    expect(await touchTargetProblems(page, TOUCH_TARGET_ASSERTED)).toEqual([]);
    await expectNoPageHorizontalOverflow(page);
  });
});
