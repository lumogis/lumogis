// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1011 — the chat journey in a real browser, at desktop and phone width: send, stop, and
// pick a model.
//
// `/api/v1/models` and `/api/v1/chat/completions` are MOCKED (the stream body shape is copied
// from library_attachment.spec.ts). The model list, privacy gating and the reply itself are computed
// on the server and are not claimed here. ChatPage.test.tsx already covers the picker and Stop in
// jsdom; what only a browser can show, and what this spec adds, is real Chromium streaming and
// abort over `fetch`, the request body the browser actually sends, and the 390 px layout.
//
// Stop: Playwright cannot hold a response open halfway, so the stop test leaves the completions
// request pending (never fulfilled) while the composer shows Stop. That proves the control, the
// abort and the return to Send; it does not claim a partial reply is kept (a Vitest case).
// C2's first run found a real bug: clicking Stop sent the message a second time, because Stop and
// Send were one <button> node in ChatComposer that turned from type "button" into "submit" before
// the click's default action. Each button now has its own `key`; C2 is the regression test.

import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const MODELS = [
  { id: "mock-a", label: "Mock A", enabled: true, is_local: true },
  { id: "mock-b", label: "Mock B", enabled: true, is_local: true },
];
const REPLY = "Hello from the mock model.";

function chatSse(): string {
  const base = { id: "e2e-chat-journey", object: "chat.completion.chunk", created: 0, model: "mock-a" };
  const events = [
    { ...base, choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }] },
    { ...base, choices: [{ index: 0, delta: { content: "Hello from " }, finish_reason: null }] },
    { ...base, choices: [{ index: 0, delta: { content: "the mock model." }, finish_reason: null }] },
    { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
  ];
  return [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join("");
}

async function mockModels(page: Page): Promise<void> {
  await page.route("**/api/v1/models", (route: Route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ models: MODELS }) }),
  );
}

async function openFreshChat(page: Page): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
  if (!(await page.getByTestId("chat-home").isVisible().catch(() => false))) {
    await page.getByRole("button", { name: /^(New chat|Start a new chat)$/ }).first().click();
  }
  await expect(page.getByRole("combobox", { name: "Model" })).toBeVisible({ timeout: 30_000 });
}

// LUM-1041: follow-up suggestions are on by default; answer them empty so a mocked answer never
// asks the live stack behind this page for a real generation. No assertion depends on them.
test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/chat/followups", (r) =>
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ suggestions: [], skipped: null }) }),
  );
});

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1011 chat journey (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("C1 send: the reply streams into the thread and the composer clears", async ({ page }) => {
      await mockModels(page);
      await page.route("**/api/v1/chat/completions", (route: Route) =>
        route.fulfill({ status: 200, contentType: "text/event-stream", body: chatSse() }),
      );
      await openFreshChat(page);

      const composer = page.getByLabel("Message", { exact: true });
      await composer.fill("Say hello");
      await page.getByRole("button", { name: "Send" }).click();

      await expect(page.getByLabel("user message")).toContainText("Say hello", { timeout: 15_000 });
      await expect(page.getByLabel("assistant message").first()).toContainText(REPLY, { timeout: 15_000 });
      await expect(composer).toHaveValue("");
      await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);
    });

    test("C2 stop: a request in flight shows Stop; clicking it aborts once and returns the composer to Send", async ({
      page,
    }) => {
      await mockModels(page);
      // Never fulfilled: the request stays in flight until the app aborts it.
      let aborted = false;
      let posts = 0;
      await page.route("**/api/v1/chat/completions", () => {
        posts += 1;
      });
      page.on("requestfailed", (req) => {
        if (req.url().includes("/api/v1/chat/completions")) aborted = true;
      });
      await openFreshChat(page);

      await page.getByLabel("Message", { exact: true }).fill("Take your time");
      await page.getByRole("button", { name: "Send" }).click();

      const stop = page.getByRole("button", { name: "Stop" });
      await expect(stop).toBeVisible({ timeout: 15_000 });
      await stop.click();

      await expect(page.getByRole("button", { name: "Send" })).toBeVisible({ timeout: 15_000 });
      await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);
      await expect.poll(() => aborted, { timeout: 15_000 }).toBe(true);
      // One Send, one Stop: exactly one request, and no second one afterwards.
      await page.waitForTimeout(2_000);
      expect(posts).toBe(1);
    });

    test("C3 model pick: choosing the second model sends its id in the next request body", async ({ page }) => {
      await mockModels(page);
      await page.route("**/api/v1/chat/completions", (route: Route) =>
        route.fulfill({ status: 200, contentType: "text/event-stream", body: chatSse() }),
      );
      await openFreshChat(page);

      await page.getByRole("combobox", { name: "Model" }).selectOption("mock-b");
      await page.getByLabel("Message", { exact: true }).fill("Which model are you?");

      const [request] = await Promise.all([
        page.waitForRequest((r) => r.url().includes("/api/v1/chat/completions") && r.method() === "POST"),
        page.getByRole("button", { name: "Send" }).click(),
      ]);
      expect((request.postDataJSON() as { model?: string }).model).toBe("mock-b");
    });
  });
}
