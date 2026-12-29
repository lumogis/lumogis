// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-48 — deep research asked for in chat, in a real browser at desktop and phone width: the
// switch in the + menu, the pill, the line with its progress and Stop, then the report with its
// links, without a reload.
//
// The whole API is MOCKED, sign-in included, so it needs no stack and no account: any server of the
// built app will do (`npm run build && npx vite preview --port 4173`, PLAYWRIGHT_BASE_URL). What a
// run does is proven in `orchestrator/tests/test_research*.py`.

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const USER = { id: "u1", email: "sam@home.lan", role: "user" };
const CHAT = "6f1f3a5e-0000-4000-8000-000000000048";
const RUN = "0b9f6f0e-0000-4000-8000-000000000048";
const QUESTION = "what heat pump suits an old house?";
const STARTED = "I'm researching this on the web. It takes a few minutes.";
const REPORT = "**Heat pumps in old houses**\n\nA high-temperature model works with old radiators [1].\n\n**Sources**\n\n1. [Heat pump guide](https://example.org/guide)";

const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });

const message = (id: string, seq: number, role: string, content: string, over: object = {}) => ({
  message_id: id,
  seq,
  role,
  content,
  status: "complete",
  created_at: "2026-12-28T10:00:00Z",
  model: null,
  ...over,
});

async function mockApi(page: Page): Promise<{ sent: Array<Record<string, unknown>>; stopped: string[]; finish: () => void }> {
  const sent: Array<Record<string, unknown>> = [];
  const stopped: string[] = [];
  let messages: object[] = [];
  let answer = STARTED;
  let research: object | null = { id: RUN, step: "reading", done: 2, total: 9 };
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
    r.fulfill(
      json({ can_act: false, pending_approvals: 0, voice_available: false, online_ai_allowed: false, web_search_available: true, research_available: true }),
    ),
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
        title: "Heat pump",
        summary: "",
        topics: [],
        entities: [],
        ended_at: "2026-12-28T10:00:00Z",
        scope: "personal",
        is_owner: true,
        messages: messages.map((m, i) => (i === 1 ? { ...m, content: answer, research } : m)),
      }),
    ),
  );
  await page.route("**/api/v1/chat/completions", (r) => {
    const body = r.request().postDataJSON() as { user_message_id: string };
    sent.push(body as Record<string, unknown>);
    const answerId = "6f1f3a5e-0000-4000-8000-000000000002";
    messages = [
      message(body.user_message_id, 1, "user", QUESTION),
      message(answerId, 2, "assistant", STARTED, { model: "Lumogis", steps: [{ kind: "web", label: "Deep research", count: 0, ran: true }] }),
    ];
    const chunk = (delta: object, lumogis?: object) =>
      `data: ${JSON.stringify({ id: "x", object: "chat.completion.chunk", created: 1, model: "Lumogis", choices: [{ index: 0, delta, finish_reason: null }], ...(lumogis ? { lumogis } : {}) })}\n\n`;
    return r.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body:
        chunk({ role: "assistant" }, { conversation: { conversation_id: CHAT, user_message_id: body.user_message_id, assistant_message_id: answerId } }) +
        chunk({ content: STARTED }) +
        "data: [DONE]\n\n",
    });
  });
  await page.route("**/api/v1/research/*/stop", (r) => {
    stopped.push(new URL(r.request().url()).pathname);
    return r.fulfill({ status: 204 });
  });
  return {
    sent,
    stopped,
    finish: () => {
      answer = REPORT;
      research = null;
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

    test("switches it on, shows the progress with Stop, then the report without a reload", async ({ page }) => {
      const core = await mockApi(page);
      await page.goto(`/chat/${CHAT}`);
      await page.getByRole("button", { name: "Attach a file or photo" }).click({ timeout: 30_000 });
      // A menu checkbox with a mouse, a switch in the phone sheet.
      await page.getByRole("menuitemcheckbox", { name: /Deep research/ }).or(page.getByRole("switch", { name: /Deep research/ })).click();
      const pill = page.getByTestId("composer-research-pill");
      await expect(pill).toBeVisible();
      expect((await new AxeBuilder({ page }).include('[data-testid="composer-research-pill"]').analyze()).violations).toEqual([]);
      await page.getByLabel("Message", { exact: true }).fill(QUESTION);
      await page.getByRole("button", { name: "Send" }).click();
      const line = page.getByTestId("research-line");
      await expect(line).toContainText("Reading page 3 of 9", { timeout: 15_000 });
      expect(core.sent).toHaveLength(1);
      expect(core.sent[0]).toMatchObject({ research: true });
      await expect(pill).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
      expect((await new AxeBuilder({ page }).include('[data-testid="research-line"]').analyze()).violations).toEqual([]);
      if (process.env.SHOTS_DIR) await page.screenshot({ path: `${process.env.SHOTS_DIR}/research-${viewport.width}.png` });
      await line.getByRole("button", { name: "Stop" }).click();
      await expect(line.getByRole("button", { name: "Stopping…" })).toBeDisabled();
      expect(core.stopped).toEqual([`/api/v1/research/${RUN}/stop`]);
      core.finish();
      await expect(page.getByRole("link", { name: "Heat pump guide" })).toBeVisible({ timeout: 15_000 });
      await expect(line).toHaveCount(0);
      if (process.env.SHOTS_DIR) await page.screenshot({ path: `${process.env.SHOTS_DIR}/report-${viewport.width}.png` });
    });
  });
}
