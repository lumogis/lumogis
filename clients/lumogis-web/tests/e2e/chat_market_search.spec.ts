// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1211 — a marketplace search asked for in chat, in a real browser at desktop and phone width:
// the line with its progress and Stop, then the answer Core wrote, without a reload.
//
// The whole API is MOCKED, sign-in included, so it needs no stack and no account: any server of the
// built app will do (`npm run build && npx vite preview --port 4173`, PLAYWRIGHT_BASE_URL). What
// Core recognises and writes is proven in `orchestrator/tests/test_market_*.py`.

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const USER = { id: "u1", email: "sam@home.lan", role: "user" };
const CHAT = "6f1f3a5e-0000-4000-8000-000000001211";
const SEARCH = "0b9f6f0e-0000-4000-8000-000000001211";
const FINAL = "**DJI drone on Facebook Marketplace**\n\n**Usual price:** $310 to $520\n\n1. $180 · DJI Mini 2 with bag · [Open offer](https://www.facebook.com/marketplace/item/1)";

const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });

const message = (seq: number, role: string, content: string, over: object = {}) => ({
  message_id: `6f1f3a5e-0000-4000-8000-00000000000${seq}`,
  seq,
  role,
  content,
  status: "complete",
  created_at: "2026-12-26T10:00:00Z",
  model: null,
  ...over,
});

async function mockApi(page: Page): Promise<{ stopped: string[]; finish: () => void }> {
  const stopped: string[] = [];
  let answer = "I'm asking the browser on your computer.";
  let search: object | null = { id: SEARCH, state: "running", site: "facebook", done: 2, total: 12 };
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
  await page.route("**/api/v1/models", (r) =>
    r.fulfill(
      json({
        models: [{ id: "llama", label: "Llama", enabled: true, is_local: true, provider: "ollama", accepts_images: true }],
        default_model_id: "llama",
        auto_can_go_online: false,
        cleaned_models: [],
      }),
    ),
  );
  await page.route("**/api/v1/conversations?*", (r) => r.fulfill(json({ conversations: [], next_cursor: null })));
  await page.route(`**/api/v1/conversations/${CHAT}`, (r) =>
    r.fulfill(
      json({
        conversation_id: CHAT,
        title: "Drone",
        summary: "",
        topics: [],
        entities: [],
        ended_at: "2026-12-26T10:00:00Z",
        scope: "personal",
        is_owner: true,
        messages: [
          message(1, "user", "check prices for a DJI drone on Marketplace"),
          message(2, "assistant", answer, { model: "Lumogis", search }),
        ],
      }),
    ),
  );
  await page.route("**/api/v1/browser/searches/*/stop", (r) => {
    stopped.push(new URL(r.request().url()).pathname);
    return r.fulfill({ status: 204 });
  });
  return {
    stopped,
    finish: () => {
      answer = FINAL;
      search = null;
    },
  };
}

test.use({
  serviceWorkers: "block",
  // For a machine whose Chromium is not the one this @playwright/test downloads.
  ...(process.env.PLAYWRIGHT_CHROMIUM_PATH ? { launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH } } : {}),
});

for (const [label, viewport] of [
  ["desktop 1280", { width: 1280, height: 800 }],
  ["phone 390", { width: 390, height: 844 }],
] as const) {
  test.describe(label, () => {
    test.use({ viewport, hasTouch: viewport.width < 500 });

    test("shows the progress with Stop, then the offers without a reload", async ({ page }) => {
      const core = await mockApi(page);
      await page.goto(`/chat/${CHAT}`);
      const line = page.getByTestId("market-search-line");
      await expect(line).toContainText("Reading offer 3 of 12", { timeout: 30_000 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
      expect((await new AxeBuilder({ page }).include('[data-testid="market-search-line"]').analyze()).violations).toEqual([]);
      if (process.env.SHOTS_DIR) await page.screenshot({ path: `${process.env.SHOTS_DIR}/search-${viewport.width}.png` });
      await line.getByRole("button", { name: "Stop" }).click();
      await expect(line.getByRole("button", { name: "Stopping…" })).toBeDisabled();
      expect(core.stopped).toEqual([`/api/v1/browser/searches/${SEARCH}/stop`]);
      core.finish();
      await expect(page.getByRole("link", { name: "Open offer" })).toBeVisible({ timeout: 15_000 });
      await expect(line).toHaveCount(0);
    });
  });
}
