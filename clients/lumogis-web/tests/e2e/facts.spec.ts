// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1222 — What Lumogis knows about you, at desktop and phone width: tell it something in chat,
// see it on the page, correct it, delete it; and keep something Lumogis noticed.
//
// The first test is live: "Remember that …" is answered by Core without a model. The models list is
// mocked so no model has to be there. The second test MOCKS the facts routes: only the model at home
// makes offers, so there is no request that seeds one; how offers are made is pytest's to prove.
//
// This spec OWNS the smoke user's facts whose text names a shoe size. Serial, one worker.

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage, smokeEmail, smokePassword } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 900 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

/** Delete what an aborted earlier run left behind. */
async function removeShoeFacts(request: APIRequestContext): Promise<void> {
  const login = await request.post("/api/v1/auth/login", { data: { email: smokeEmail, password: smokePassword } });
  expect(login.ok(), `API login failed: ${login.status()}`).toBeTruthy();
  const headers = {
    Authorization: `Bearer ${((await login.json()) as { access_token: string }).access_token}`,
    Origin: new URL(login.url()).origin,
  };
  const res = await request.get("/api/v1/me/facts", { headers });
  expect(res.ok()).toBeTruthy();
  for (const f of ((await res.json()) as { facts: Array<{ id: string; text: string; mine: boolean }> }).facts) {
    if (!f.mine || !f.text.includes("shoe size")) continue;
    expect((await request.delete(`/api/v1/me/facts/${f.id}`, { headers })).ok()).toBeTruthy();
  }
}

async function noHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

async function openFacts(page: Page): Promise<void> {
  await page.goto("/settings/facts");
  await expect(page.getByRole("heading", { level: 1, name: "What Lumogis knows about you" })).toBeVisible({
    timeout: 30_000,
  });
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("lumogis-followups-hidden", "1"));
});

for (const viewport of VIEWPORTS) {
  test.describe(`LUM-1222 facts at ${viewport.label}`, () => {
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
    test.describe.configure({ mode: "serial" });
    test.use({ viewport: viewport.size, hasTouch: viewport.size.width < 720 });

    test("tell, see, correct, delete", async ({ page, request }) => {
      await removeShoeFacts(request);
      await page.route("**/api/v1/models", (route) =>
        route.fulfill({ json: { models: [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true }] } }),
      );
      await loginWithSmokeCredentials(page);
      await page.goto("/chat");
      await page.getByLabel("Message", { exact: true }).fill("Remember that my shoe size is 42 wide.");
      await page.getByRole("button", { name: "Send" }).click();
      const answer = page.getByLabel("assistant message").last();
      await expect(answer).toContainText("I'll remember that", { timeout: 30_000 });
      await answer.getByRole("link", { name: "What Lumogis knows about you" }).click();

      await expect(page).toHaveURL(/\/settings\/facts$/);
      const row = page.getByTestId("fact-row").filter({ hasText: "shoe size" });
      await expect(row).toContainText("You told Lumogis");
      await noHorizontalScroll(page);
      const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
      expect(axe.violations).toEqual([]);

      await row.getByRole("button", { name: /^Correct:/ }).click();
      await page.getByLabel("Correct this fact").fill("My shoe size is 43 wide.");
      await page.getByLabel("Correct this fact").press("Enter");
      await expect(row).toContainText("43 wide");

      await row.getByRole("button", { name: /^Delete:/ }).click();
      const dialog = page.getByRole("alertdialog");
      await expect(dialog).toContainText("The chat where you said it stays, and so does a chat summary you shared.");
      await dialog.getByRole("button", { name: "Delete fact" }).click();
      await expect(row).toHaveCount(0);
      await expect(page.getByLabel("One thing to remember")).toBeVisible();
    });

    test("keep something Lumogis noticed", async ({ page }) => {
      let kept = false;
      const offer = {
        id: "00000000-0000-4000-8000-000000001222",
        text: "I am allergic to nuts.",
        conversation_id: null,
        title: null,
        said_at: "2026-12-28T10:00:00Z",
      };
      await page.route(/\/api\/v1\/me\/facts(\/|\?|$)/, (route) => {
        if (route.request().url().endsWith("/keep")) {
          kept = true;
          return route.fulfill({
            json: {
              ...offer,
              mine: true,
              shared: false,
              shared_by: null,
              source: { kind: "noticed", conversation_id: null, title: null },
              updated_at: offer.said_at,
            },
          });
        }
        return route.fulfill({
          json: { facts: [], offers: kept ? [] : [offer], can_notice: true, limits: { text: 300, facts: 300 } },
        });
      });
      await loginWithSmokeCredentials(page);
      await openFacts(page);
      await expect(page.getByLabel("Fact Lumogis noticed")).toHaveValue(offer.text);
      await noHorizontalScroll(page);
      await page.getByRole("button", { name: "Keep" }).click();
      await expect(page.getByTestId("fact-offer")).toHaveCount(0);
      expect(kept).toBe(true);
    });
  });
}
