// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis
//
// LUM-420 — Playwright mobile smoke for the collapsible conversation sidebar.
// Parent: LUM-162 (conversation history UI). The /chat layout is a CSS grid
// (.lumogis-chat) that collapses from `260px 1fr` (>=720px container) to a
// single `1fr` column on a narrow viewport, so the conversation sidebar stacks
// ABOVE the chat transcript instead of sitting beside it. This smoke pins that
// responsive behaviour at a phone viewport (and the side-by-side layout at
// desktop width as a counter-check).
//
// LUM-994: the list is one "Chats" list of saved chats; the old "Open in this tab"
// section (per-tab threads) is gone, so no heading of that name may appear.
//
// Harness contract (same as chat-conversation-history / phase_2b specs):
//   * The Lumogis stack must be running (Caddy + lumogis-web + orchestrator +
//     Postgres) so the SPA shell + real auth flow work. There is no Playwright
//     `webServer`, so this test test.skip without smoke creds + a live stack.
//   * Credentials (family-LAN smoke user):
//       export LUMOGIS_WEB_SMOKE_EMAIL=...
//       export LUMOGIS_WEB_SMOKE_PASSWORD='...'   # >= 12 chars

import { test, expect } from "@playwright/test";

import {
  dismissOnboardingIfPresent,
  hasSmokeCreds,
  loginWithSmokeCredentials,
  smokeCredsSkipMessage,
} from "./smoke-auth";
import { expectNoPageHorizontalOverflow } from "./layout";

test.describe("Chat conversation sidebar — responsive collapse", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("mobile (390x844): the chat list opens from Chats in a sheet; the chat fills the screen", async ({
    page,
  }) => {
    // LUM-993 Pass 2b: on a phone the list is a sheet, not a block stacked above the chat.
    await page.setViewportSize({ width: 390, height: 844 });
    await loginWithSmokeCredentials(page);
    await page.goto("/chat");
    await dismissOnboardingIfPresent(page);

    const main = page.getByRole("region", { name: /^chat$/i });
    await expect(main).toBeVisible();
    await expect(page.getByRole("complementary", { name: /conversations/i })).toBeHidden();

    await page.getByRole("button", { name: "Chats" }).click();
    const sheet = page.getByRole("dialog", { name: "Chats" });
    await expect(sheet.getByTestId("conversation-sidebar")).toBeVisible();
    await expect(sheet.getByRole("heading", { name: "Open in this tab" })).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(sheet).toHaveCount(0);

    await expectNoPageHorizontalOverflow(page);
  });

  test("desktop (1280x900): sidebar sits beside the transcript", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await loginWithSmokeCredentials(page);
    await page.goto("/chat");
    await dismissOnboardingIfPresent(page);

    const sidebar = page.getByRole("complementary", { name: /conversations/i });
    const main = page.getByRole("region", { name: /^chat$/i });
    await expect(sidebar).toBeVisible();
    await expect(main).toBeVisible();
    await expect(sidebar.getByRole("heading", { name: "Chats" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Open in this tab" })).toHaveCount(0);

    const sb = await sidebar.boundingBox();
    const mb = await main.boundingBox();
    expect(sb).not.toBeNull();
    expect(mb).not.toBeNull();
    // Two-column: sidebar is left of the transcript and they share a row.
    expect(sb!.x + sb!.width).toBeLessThanOrEqual(mb!.x + 2);
    expect(Math.abs(sb!.y - mb!.y)).toBeLessThanOrEqual(8);
  });
});
