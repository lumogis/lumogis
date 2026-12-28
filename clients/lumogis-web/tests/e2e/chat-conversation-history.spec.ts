// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-414 / LUM-994 — Playwright chat e2e for the /chat saved-chat list: a chat is
// listed straight away, opens at /chat/<id>, survives a reload, shows in a second tab
// (here at a phone width), and renames and deletes everywhere. Parent: LUM-162
// (conversation history UI, docs/decisions/074-lum-162-conversation-history-ui.md).
// Rewritten in LUM-994: the old spec mocked continue/messages/PUT around a chat that
// only existed after a summary; chats are now saved on the server as you go.
//
// WHAT THIS SPEC DOES NOT PROVE (pytest does, in Core): the order of the list and of a
// chat's messages, paging, when a summary appears, and entity counts. Asserting them
// here would only re-test server-computed values through a browser. This spec proves the
// browser side: what the page shows from the saved chat, the URL, and the actions.
//
// Harness contract (same as first_slice / admin_shell / onboarding specs):
//   * The Lumogis stack (Caddy + lumogis-web + orchestrator + Postgres) must be running.
//     There is no Playwright `webServer` in playwright.config.ts, so these tests
//     test.skip without smoke creds + a live stack. No route is mocked.
//   * Credentials (family-LAN smoke user):
//       export LUMOGIS_WEB_SMOKE_EMAIL=...
//       export LUMOGIS_WEB_SMOKE_PASSWORD='...'   # >= 12 chars
//   * Optional: PLAYWRIGHT_BASE_URL=http://other-host
//
// Seeding: through the real `PUT /api/v1/conversations/{id}` + `POST .../messages`
// (`seedSavedChat`), because the slim CI stack has no model, so the chat route's own
// writer cannot run there. That writer is covered by chat-saved-live.spec.ts
// (Ollama lane) and, in CI, by test_web_turn_body_contract (pytest, real Postgres).
//
// "A second device" is a second tab of the same browser context: a second login as the
// smoke user would revoke the first tab's refresh token (single active jti, see
// session-harness.ts). The other tab is given a phone viewport.

import { test, expect, type Page } from "@playwright/test";

import { seedSavedChat } from "./session-harness";
import {
  dismissOnboardingIfPresent,
  hasSmokeCreds,
  loginWithSmokeCredentials,
  smokeCredsSkipMessage,
} from "./smoke-auth";

function historyRow(page: Page, conversationId: string) {
  return page.getByTestId("conversation-sidebar").locator(`[data-conversation-id="${conversationId}"]`);
}

/** Make a tab that was in the background read the list again, the way a return to the tab does. */
async function returnToTab(page: Page): Promise<void> {
  await page.bringToFront();
  await page.evaluate(() => {
    document.dispatchEvent(new Event("visibilitychange"));
    window.dispatchEvent(new Event("focus"));
  });
}

test.describe("LUM-994 saved chats (desktop)", () => {
  // Same contract as the rest of the e2e suite: requires a live stack + creds.
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.describe.configure({ timeout: 180_000 });

  test("List: a saved chat is listed with no summary, opens at /chat/<id>, and a reload keeps it", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await expect(page).toHaveURL(/\/chat$/);
    const title = `E2E roof chat ${Date.now()}`;
    const chat = await seedSavedChat(page, { title });

    await page.reload();
    await dismissOnboardingIfPresent(page);
    // `Reload` at /chat is a new chat (no redirect: nothing was open in this tab).
    const row = historyRow(page, chat.conversation_id);
    await expect(row).toBeVisible();
    // VERIFY-PLAN: exact match — a substring also hits the row's "Actions for <title>" button.
    await expect(row.getByRole("button", { name: title, exact: true })).toBeVisible();
    // Listed from its first message: no summary line has been made, and none is shown.
    await expect(row.locator("span.text-xs")).toHaveCount(0);
    await expect(page.getByTestId("conversation-sidebar").getByText("Today", { exact: true })).toBeVisible();

    // The row's first button opens it. LUM-1095: the row's one "⋯" (Actions) sits beside the
    // title, not over it, so a click at the title's centre opens the chat.
    const open = row.getByRole("button").first();
    await open.scrollIntoViewIfNeeded();
    await open.click();
    await expect(page).toHaveURL(new RegExp(`/chat/${chat.conversation_id}$`));
    const transcript = page.getByRole("region", { name: /conversation transcript/i });
    await expect(transcript.getByText("What did the roofer quote for the garage roof?")).toBeVisible();
    await expect(transcript.getByText("They quoted 2,400 for the garage roof last spring.")).toBeVisible();

    await page.reload();
    await dismissOnboardingIfPresent(page);
    await expect(page).toHaveURL(new RegExp(`/chat/${chat.conversation_id}$`));
    await expect(
      page.getByRole("region", { name: /conversation transcript/i }).getByText("They quoted 2,400 for the garage roof last spring."),
    ).toBeVisible();
  });

  test("Deep links: /chat/<id> opens the chat, and an old /chat?session=<id> link lands on it", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    const chat = await seedSavedChat(page, { title: `E2E deep link ${Date.now()}` });

    await page.goto(`/chat/${chat.conversation_id}`);
    await expect(
      page.getByRole("region", { name: /conversation transcript/i }).getByText("What did the roofer quote for the garage roof?"),
    ).toBeVisible();

    await page.goto(`/chat?session=${chat.conversation_id}`);
    await expect(page).toHaveURL(new RegExp(`/chat/${chat.conversation_id}$`));
    await expect(
      page.getByRole("region", { name: /conversation transcript/i }).getByText("They quoted 2,400 for the garage roof last spring."),
    ).toBeVisible();
  });

  test("Another tab at a phone width lists and opens the chat; a rename and a delete reach it", async ({ page, context }) => {
    await loginWithSmokeCredentials(page);
    const title = `E2E two tabs ${Date.now()}`;
    const chat = await seedSavedChat(page, { title });
    await page.reload();
    await dismissOnboardingIfPresent(page);
    await expect(historyRow(page, chat.conversation_id)).toBeVisible();

    // The second tab: phone width, so the list is in the Chats sheet.
    const phone = await context.newPage();
    await phone.setViewportSize({ width: 390, height: 844 });
    await phone.goto("/chat");
    await expect(phone.getByTestId("lumogis-shell")).toBeVisible({ timeout: 60_000 });
    await dismissOnboardingIfPresent(phone);
    await phone.getByRole("button", { name: "Chats" }).click();
    const sheet = phone.getByRole("dialog", { name: "Chats" });
    const phoneRow = sheet.locator(`[data-conversation-id="${chat.conversation_id}"]`);
    await expect(phoneRow).toBeVisible();
    // This tab has a mouse: hovering the row shows its "⋯" beside the title (LUM-1095), so a
    // click at the title's centre opens the chat.
    await phoneRow.getByRole("button").first().click();
    await expect(phone).toHaveURL(new RegExp(`/chat/${chat.conversation_id}$`));
    await expect(
      phone.getByRole("region", { name: /conversation transcript/i }).getByText("They quoted 2,400 for the garage roof last spring."),
    ).toBeVisible();

    // Rename on the desktop tab: Enter saves, and the other tab shows it once it is focused again.
    await page.bringToFront();
    const renamed = `${title} renamed`;
    const row = historyRow(page, chat.conversation_id);
    await row.getByRole("button", { name: `Actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Rename" }).click();
    const field = page.getByRole("textbox", { name: "Chat title" });
    await field.fill(renamed);
    // The new title shows before Core has saved it, so wait for the save: the other tab reads it from Core.
    const saved = page.waitForResponse(
      (r) => r.request().method() === "PUT" && r.url().endsWith(`/api/v1/conversations/${chat.conversation_id}`),
    );
    await field.press("Enter");
    await expect(row.getByRole("button", { name: renamed, exact: true })).toBeVisible();
    expect((await saved).ok()).toBe(true);

    await returnToTab(phone);
    await phone.getByRole("button", { name: "Chats" }).click();
    await expect(
      phone.getByRole("dialog", { name: "Chats" }).locator(`[data-conversation-id="${chat.conversation_id}"]`).getByRole("button", { name: renamed, exact: true }),
    ).toBeVisible();
    await phone.keyboard.press("Escape");

    // Delete on the desktop tab: gone from this list, and from the other tab's after focus.
    await page.bringToFront();
    await row.getByRole("button", { name: `Actions for ${renamed}` }).click();
    await page.getByRole("menuitem", { name: "Delete chat" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete chat" }).click();
    await expect(historyRow(page, chat.conversation_id)).toHaveCount(0);

    await returnToTab(phone);
    await phone.getByRole("button", { name: "Chats" }).click();
    await expect(
      phone.getByRole("dialog", { name: "Chats" }).locator(`[data-conversation-id="${chat.conversation_id}"]`),
    ).toHaveCount(0);
    await phone.close();
  });

  test("Delete: removing the open chat takes you to a new chat, and the row is gone after a reload (real DELETE)", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    const title = `E2E delete ${Date.now()}`;
    const chat = await seedSavedChat(page, { title });
    await page.goto(`/chat/${chat.conversation_id}`);
    await dismissOnboardingIfPresent(page);

    const row = historyRow(page, chat.conversation_id);
    await expect(row).toBeVisible();
    await row.getByRole("button", { name: `Actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Delete chat" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete chat" }).click();

    await expect(page).toHaveURL(/\/chat$/);
    await expect(historyRow(page, chat.conversation_id)).toHaveCount(0);
    await page.reload();
    await dismissOnboardingIfPresent(page);
    await expect(historyRow(page, chat.conversation_id)).toHaveCount(0);

    // The id is gone for good: opening it says so instead of showing an empty chat.
    await page.goto(`/chat/${chat.conversation_id}`);
    await expect(page.getByRole("alert").filter({ hasText: "This chat was deleted." })).toBeVisible();
    await expect(page).toHaveURL(/\/chat$/);
  });
});
