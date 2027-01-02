// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1018 — personal instructions, end to end on a live stack: Settings → How Lumogis answers
// you (fill, switch, Save, reload), and the line under the chat box while they are on.
//
// Nothing is mocked (no `page.route` for /api/v1/me/instructions).
//
// NOT asserted here, on purpose (the vacuous-test principle): that an instruction changes the
// answer. The instructions are added to the system prompt by Core, not sent by the browser, so a
// browser test would have to stub /api/v1/chat/completions and would only re-check its own stub.
// pytest proves it through Core with a fake model (test_member_instructions_answer.py, C11) and
// scripts/eval/chat_injection_eval.py (group `member`) measures it on a real model. P2-P4 never
// send a chat message: the hint depends only on GET /api/v1/me/instructions, so no live model or
// model catalogue is needed.
//
// Run (see `make web-e2e-prove`):
//   npx playwright test tests/e2e/personal_instructions.spec.ts --project=chromium-smoke-shared-user
//
// This spec OWNS the smoke user's instructions row: it is emptied (and switched on) before and
// after, so an aborted earlier run heals. Serial, single worker (shared-user project).

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import {
  hasSmokeCreds,
  loginWithSmokeCredentials,
  smokeCredsSkipMessage,
  smokeEmail,
  smokePassword,
} from "./smoke-auth";

const ABOUT = "I'm a nurse working shifts.";
const STYLE = "Always answer in one sentence.";

/** A bearer token minted with an API login (the UI keeps its token in memory). */
async function resetRow(request: APIRequestContext): Promise<void> {
  const login = await request.post("/api/v1/auth/login", {
    data: { email: smokeEmail, password: smokePassword },
  });
  expect(login.ok(), `API login failed: ${login.status()}`).toBeTruthy();
  const token = ((await login.json()) as { access_token: string }).access_token;
  const put = await request.put("/api/v1/me/instructions", {
    headers: { Authorization: `Bearer ${token}` },
    data: { about_you: "", answer_style: "", enabled: true, use_facts: true },
  });
  expect(put.ok(), `reset failed: ${put.status()}`).toBeTruthy();
}

async function openPage(page: Page): Promise<void> {
  await page.goto("/settings/instructions");
  await expect(page.getByRole("heading", { level: 1, name: "How Lumogis answers you" })).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByLabel("How Lumogis should answer")).toBeVisible();
}

/** LUM-1222: "About you" is on What Lumogis knows about you. */
async function openAboutYou(page: Page): Promise<void> {
  await page.goto("/settings/facts");
  await expect(page.getByRole("heading", { level: 1, name: "What Lumogis knows about you" })).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByLabel("About you", { exact: true })).toBeVisible();
}

async function noHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

// LUM-1041: follow-up suggestions are off here, so live timings stay comparable. Their cost on a
// real model is measured on purpose (LUM-1041 Pass 0; LUM-1027 decides for its own perf run).
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("lumogis-followups-hidden", "1"));
});

test.describe("LUM-1018 personal instructions (live)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.describe.configure({ mode: "serial" });

  test.beforeAll(async ({ playwright, baseURL }) => {
    if (!hasSmokeCreds) return;
    const ctx = await playwright.request.newContext({ baseURL });
    try {
      await resetRow(ctx);
    } finally {
      await ctx.dispose();
    }
  });

  test.afterAll(async ({ playwright, baseURL }) => {
    if (!hasSmokeCreds) return;
    const ctx = await playwright.request.newContext({ baseURL });
    try {
      await resetRow(ctx);
    } finally {
      await ctx.dispose();
    }
  });

  test.describe("desktop 1280x900", () => {
    test.use({ viewport: { width: 1280, height: 900 } });

    test("P1 fill both boxes, Save, reload: the values persist; axe is clean", async ({ page }) => {
      await loginWithSmokeCredentials(page);
      await openAboutYou(page);
      await page.getByLabel("About you", { exact: true }).fill(ABOUT);
      await page.getByRole("button", { name: "Save", exact: true }).click();
      await expect(page.getByText("Saved.", { exact: true })).toBeVisible();
      await openPage(page);

      await page.getByLabel("How Lumogis should answer").fill(STYLE);
      await expect(page.getByRole("switch", { name: "Use these in my chats" })).toBeChecked();
      await page.getByRole("button", { name: "Save" }).click();
      await expect(page.getByText("Saved.", { exact: true })).toBeVisible();

      await page.reload();
      await expect(page.getByLabel("How Lumogis should answer")).toHaveValue(STYLE, { timeout: 30_000 });
      await expect(page.getByRole("switch", { name: "Use these in my chats" })).toBeChecked();

      const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
      expect(axe.violations).toEqual([]);
    });

    test("P2 the chat shows the hint, and its link opens the page", async ({ page }) => {
      await loginWithSmokeCredentials(page);
      await expect(page.getByTestId("personal-instructions-hint")).toBeVisible({ timeout: 30_000 });
      await page.getByTestId("personal-instructions-hint").getByRole("link", { name: "Change" }).click();
      await expect(page).toHaveURL(/\/settings\/instructions$/);
      await expect(page.getByLabel("How Lumogis should answer")).toHaveValue(STYLE, { timeout: 30_000 });
    });

    test("P3 switch off and Save: the answer style stops; About you keeps the hint", async ({ page }) => {
      await loginWithSmokeCredentials(page);
      await openPage(page);
      await page.getByRole("switch", { name: "Use these in my chats" }).click();
      await page.getByRole("button", { name: "Save" }).click();
      await expect(page.getByText("Saved.", { exact: true })).toBeVisible();
      await expect(page.getByLabel("How Lumogis should answer")).toHaveValue(STYLE);

      await page.goto("/chat");
      await expect(page.getByTestId("lumogis-shell")).toBeVisible({ timeout: 30_000 });
      await expect(
        page.getByTestId("personal-instructions-hint").getByRole("link", { name: "Change" }),
      ).toHaveAttribute("href", "/settings/facts");

      // Turn it back on for the phone-size test.
      await openPage(page);
      await page.getByRole("switch", { name: "Use these in my chats" }).click();
      await page.getByRole("button", { name: "Save" }).click();
      await expect(page.getByText("Saved.", { exact: true })).toBeVisible();
    });
  });

  test.describe("phone 390x844", () => {
    test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

    test("P4 the page is usable (no sideways scroll, Save reachable) and the hint shows in chat", async ({ page }) => {
      await loginWithSmokeCredentials(page);
      await openPage(page);
      await noHorizontalScroll(page);
      await openAboutYou(page);
      await noHorizontalScroll(page);
      await page.getByLabel("About you", { exact: true }).fill(`${ABOUT} Night shifts.`);
      // The tab bar steps aside while you type (tokens.css). The Save press below, with the
      // field still focused, is the regression test for the tap its return used to eat (LUM-1048).
      await expect(page.locator(".lumogis-shell__bottom")).toBeHidden();
      const save = page.getByRole("button", { name: "Save", exact: true });
      await save.scrollIntoViewIfNeeded();
      await expect(save).toBeVisible();
      await expect(save).toBeEnabled();
      await save.click();
      await expect(page.getByText("Saved.", { exact: true })).toBeVisible();

      await page.goto("/chat");
      await expect(page.getByTestId("personal-instructions-hint")).toBeVisible({ timeout: 30_000 });
      await noHorizontalScroll(page);
    });
  });
});
