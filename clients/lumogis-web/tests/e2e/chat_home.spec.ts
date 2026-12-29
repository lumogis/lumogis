// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Chat home (LUM-993 Pass 2b), against a running stack with smoke
// credentials: an empty chat shows the heading and the composer, centred; the
// model chip and Send sit inside the composer; one history line with an (i)
// replaces the old "ephemeral" sentences; on a phone the chat list opens from
// "Chats", and the composer stays on screen in a short viewport.
//
// The keyboard case is a 390×500 viewport in Chromium. Safari ignores
// `interactive-widget=resizes-content`, so the real iPhone keyboard is the
// manual Safari check in the plan's Definition of done.

import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

async function openEmptyChat(page: Page): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
  // A thread restored from this tab may not be empty; start a fresh one.
  if (!(await page.getByTestId("chat-home").isVisible().catch(() => false))) {
    await page.getByRole("button", { name: /^(New chat|Start a new chat)$/ }).first().click();
  }
  await expect(page.getByTestId("chat-home")).toBeVisible();
}

test.describe("Chat home, wide screen", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 1280, height: 800 } });

  test("heading and composer centred; chip and Send inside; one history line; axe clean", async ({ page }) => {
    await openEmptyChat(page);
    const home = page.getByTestId("chat-home");
    await expect(home.getByRole("heading", { level: 1, name: "What can I help you with?" })).toBeVisible();

    const form = home.locator("form").filter({ has: page.getByLabel("Message", { exact: true }) });
    // LUM-1224: the slim test stack has no local model, and no online one is on, so the chip in
    // the composer is the "No model available" link. A stack with a model
    // (LUMOGIS_E2E_EXPECT_OLLAMA=1) shows the picker.
    const chip =
      process.env.LUMOGIS_E2E_EXPECT_OLLAMA === "1"
        ? form.getByRole("combobox", { name: "Model" })
        : form.getByRole("link", { name: /^No model available/ });
    await expect(chip).toBeVisible({ timeout: 30_000 });
    await expect(form.getByRole("button", { name: "Send" })).toBeDisabled();

    // Centred in the chat column (within a few pixels).
    // VERIFY-PLAN: exact — "Chat" also substring-matches the sidebar region titled "Chats" (LUM-994).
    const col = await page.getByRole("region", { name: "Chat", exact: true }).boundingBox();
    const box = await form.boundingBox();
    expect(col && box).toBeTruthy();
    const colMid = col!.x + col!.width / 2;
    const boxMid = box!.x + box!.width / 2;
    expect(Math.abs(colMid - boxMid)).toBeLessThan(8);

    await expect(page.getByText("Chats are saved to your account. Open them on any device.")).toBeVisible();
    await expect(page.getByRole("button", { name: "About chat history" })).toBeVisible();
    await expect(page.getByText(/ephemeral/i)).toHaveCount(0);

    await form.getByLabel("Message", { exact: true }).fill("Hello");
    await expect(form.getByRole("button", { name: "Send" })).toBeEnabled();

    const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    const serious = axe.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(serious, JSON.stringify(serious, null, 2)).toHaveLength(0);
  });
});

test.describe("Chat home, phone", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("the chat list opens from Chats; no sideways scroll", async ({ page }) => {
    await openEmptyChat(page);
    // LUM-1048: there is no "Conversations" column at any width (one sidebar); on a phone
    // the shell's sidebar is hidden too, so the list is only behind Chats.
    await expect(page.getByRole("complementary", { name: "Conversations" })).toHaveCount(0);
    await page.getByRole("button", { name: "Chats" }).click();
    const sheet = page.getByRole("dialog", { name: "Chats" });
    await expect(sheet.getByRole("button", { name: "New chat", exact: true })).toBeVisible();
    // LUM-994: one "Chats" list of saved chats (the sheet's own title is also "Chats").
    await expect(sheet.getByTestId("conversation-sidebar").getByRole("heading", { name: "Chats" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(sheet).toHaveCount(0);
    const over = await page.evaluate(() => {
      const main = document.getElementById("lumogis-main");
      return Math.max(document.body.scrollWidth - document.body.clientWidth, main ? main.scrollWidth - main.clientWidth : 0);
    });
    expect(over).toBeLessThanOrEqual(1);
  });

  test("on a phone the box is below the heading and the suggestions", async ({ page }) => {
    // LUM-1047 fix pass (E1): the box sits where it stays after the first message.
    await openEmptyChat(page);
    const home = page.getByTestId("chat-home");
    const form = home.locator("form").filter({ has: page.getByLabel("Message", { exact: true }) });
    const heading = (await home.getByRole("heading", { level: 1 }).boundingBox())!;
    const box = (await form.boundingBox())!;
    expect(heading.y).toBeLessThan(box.y);
    const gate = page.getByTestId("wow-gate");
    if (await gate.isVisible().catch(() => false)) {
      const g = (await gate.boundingBox())!;
      expect(heading.y).toBeLessThan(g.y);
      expect(g.y).toBeLessThan(box.y);
    }
    const height = await page.evaluate(() => innerHeight);
    expect(box.y).toBeGreaterThan(0.5 * height);
  });
});

test.describe("Chat home, phone with the keyboard open", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 500 }, hasTouch: true });

  test("the composer stays on screen", async ({ page }) => {
    await openEmptyChat(page);
    const input = page.getByTestId("chat-home").getByLabel("Message", { exact: true });
    await input.click();
    await input.fill("Is the composer still visible?");
    await expect(input).toBeInViewport();
    await expect(page.getByTestId("chat-home").getByRole("button", { name: "Send" })).toBeInViewport();
  });
});
