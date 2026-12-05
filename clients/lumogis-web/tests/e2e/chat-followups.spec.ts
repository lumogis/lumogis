// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1041 — suggested follow-up questions in a real browser, at desktop and phone width:
// they show under the latest answer only, a tap sends one as the next question, the switch in
// Look and feel stops the request, a failure shows nothing, and the buttons are big enough to tap.
//
// `/api/v1/models`, `/api/v1/chat/completions`, `/api/v1/chat/followups` and
// `/api/v1/conversations/*` are MOCKED. The suggestion TEXT is server-computed, so asserting it
// here would only re-check this stub (vacuous-test principle): how Core makes, cleans and limits
// suggestions is proved by orchestrator/tests/test_chat_followups_service.py and
// test_api_v1_chat_followups.py, and on a real model by the LUM-1041 Pass 0 measurements. This
// spec asserts browser behaviour only: when the page asks, what it shows, and what a tap sends.
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials).

import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const MODELS = [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true }];
const SUGGESTIONS = ["What does the policy cover?", "When does it renew?", "Can I pay monthly?"];

interface Row {
  message_id: string;
  seq: number;
  role: "user" | "assistant";
  content: string;
  status: "complete";
  created_at: string;
  model: string | null;
}

/** A tiny stand-in for Core's saved chat, enough to feed the page's refetches. */
class Chat {
  id = "";
  rows: Row[] = [];
  bodies: Array<Record<string, unknown>> = [];
  next = 0;

  reply(n: number): string {
    return `Answer number ${n} from the mock model.`;
  }

  sse(userId: string, assistantId: string, text: string): string {
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "mock-a" };
    const events = [
      {
        ...base,
        choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }],
        lumogis: { conversation: { conversation_id: this.id, user_message_id: userId, assistant_message_id: assistantId } },
      },
      { ...base, choices: [{ index: 0, delta: { content: text }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
    ];
    return [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join("");
  }

  turn(route: Route): Promise<void> {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    this.bodies.push(body);
    this.id = body.conversation_id as string;
    const wire = body.messages as Array<{ content: string }>;
    const userId = body.user_message_id as string;
    const n = ++this.next;
    const assistantId = `a-${n}-${userId}`;
    const text = this.reply(n);
    const mk = (role: Row["role"], id: string, content: string): Row => ({
      message_id: id,
      seq: this.rows.length + 1,
      role,
      content,
      status: "complete",
      created_at: "2026-12-02T10:00:00Z",
      model: "mock-a",
    });
    this.rows.push(mk("user", userId, wire[wire.length - 1]!.content));
    this.rows.push(mk("assistant", assistantId, text));
    return route.fulfill({ status: 200, contentType: "text/event-stream", body: this.sse(userId, assistantId, text) });
  }
}

type FollowUpsMode = "ok" | "500" | "hang";

async function setup(page: Page, chat: Chat, followUps: { mode: FollowUpsMode; calls: number }): Promise<void> {
  const ok = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/v1/models", (r) => r.fulfill(ok({ models: MODELS })));
  await page.route("**/api/v1/chat/completions", (r) => chat.turn(r));
  await page.route("**/api/v1/chat/followups", (r) => {
    followUps.calls += 1;
    if (followUps.mode === "hang") return; // never answered
    if (followUps.mode === "500") return r.fulfill({ status: 500, contentType: "application/json", body: '{"detail":"boom"}' });
    return r.fulfill(ok({ suggestions: SUGGESTIONS, skipped: null }));
  });
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (r) => r.fulfill(ok({ conversations: [], next_cursor: null })));
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (r) => {
    if (r.request().method() !== "GET") return r.fulfill({ status: 202, contentType: "application/json", body: "{}" });
    return r.fulfill(
      ok({
        conversation_id: chat.id,
        title: "Chat",
        summary: "",
        topics: [],
        entities: [],
        ended_at: "2026-12-02T10:00:00Z",
        scope: "personal",
        messages: chat.rows,
        model: "mock-a",
        read_only: false,
        share_status: "personal",
        is_owner: true,
        can_share: false,
        shared_summary: null,
      }),
    );
  });
}

async function openFreshChat(page: Page): Promise<void> {
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
  if (!(await page.getByTestId("chat-home").isVisible().catch(() => false))) {
    await page.getByRole("button", { name: /^(New chat|Start a new chat)$/ }).first().click();
  }
  await expect(page.getByRole("combobox", { name: "Model" })).toBeVisible({ timeout: 30_000 });
}

async function ask(page: Page, text: string): Promise<void> {
  await page.getByLabel("Message", { exact: true }).fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

const group = (page: Page) => page.getByRole("group", { name: "Suggested follow-ups" });

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1041 follow-up suggestions (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("they show under the latest answer only; a tap sends one as the next question", async ({ page }) => {
      const chat = new Chat();
      const fu = { mode: "ok" as FollowUpsMode, calls: 0 };
      await setup(page, chat, fu);
      await loginWithSmokeCredentials(page);
      await openFreshChat(page);
      await ask(page, "When is my home insurance renewal?");
      const first = page.getByLabel("assistant message").first();
      await expect(first).toContainText(chat.reply(1), { timeout: 15_000 });
      await expect(first.getByRole("group", { name: "Suggested follow-ups" }).getByRole("button")).toHaveCount(3);

      await first.getByRole("button", { name: SUGGESTIONS[1] }).click();
      const second = page.getByLabel("assistant message").nth(1);
      await expect(second).toContainText(chat.reply(2), { timeout: 15_000 });
      const wire = chat.bodies[1]!.messages as Array<{ role: string; content: string }>;
      expect(wire[wire.length - 1]).toEqual({ role: "user", content: SUGGESTIONS[1] });
      await expect(first.getByRole("group", { name: "Suggested follow-ups" })).toHaveCount(0);
      await expect(second.getByRole("group", { name: "Suggested follow-ups" })).toBeVisible();
      await expect(group(page)).toHaveCount(1);
    });

    test("switched off in Look and feel: no request and no block", async ({ page }) => {
      const chat = new Chat();
      const fu = { mode: "ok" as FollowUpsMode, calls: 0 };
      await setup(page, chat, fu);
      let requests = 0;
      page.on("request", (r) => {
        if (r.url().includes("/api/v1/chat/followups")) requests += 1;
      });
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/appearance");
      const sw = page.getByRole("switch", { name: "Suggest follow-up questions" });
      await expect(sw).toBeChecked({ timeout: 30_000 });
      await sw.click();
      await expect(sw).not.toBeChecked();

      await openFreshChat(page);
      await ask(page, "When is my home insurance renewal?");
      await expect(page.getByLabel("assistant message").first()).toContainText(chat.reply(1), { timeout: 15_000 });
      // Give a request that should not happen the time it would have taken.
      await page.waitForTimeout(1_000);
      expect(requests).toBe(0);
      await expect(group(page)).toHaveCount(0);
    });

    for (const mode of ["500", "hang"] as const) {
      test(`a failed request (${mode}) shows nothing and the composer stays usable`, async ({ page }) => {
        const chat = new Chat();
        const fu = { mode: mode as FollowUpsMode, calls: 0 };
        await setup(page, chat, fu);
        await loginWithSmokeCredentials(page);
        await openFreshChat(page);
        await ask(page, "When is my home insurance renewal?");
        await expect(page.getByLabel("assistant message").first()).toContainText(chat.reply(1), { timeout: 15_000 });
        await expect.poll(() => fu.calls).toBe(1);
        await page.waitForTimeout(500);
        await expect(group(page)).toHaveCount(0);
        await expect(page.getByRole("alert")).toHaveCount(0);
        await expect(page.getByText(/boom|went wrong/i)).toHaveCount(0);
        await ask(page, "And the price?");
        await expect(page.getByLabel("assistant message").nth(1)).toContainText(chat.reply(2), { timeout: 15_000 });
      });
    }

    if (vp.label === "390") {
      test("phone: each suggestion is at least 44 px tall and the block fits the width", async ({ page }) => {
        const chat = new Chat();
        const fu = { mode: "ok" as FollowUpsMode, calls: 0 };
        await setup(page, chat, fu);
        await loginWithSmokeCredentials(page);
        await openFreshChat(page);
        await ask(page, "When is my home insurance renewal?");
        await expect(group(page).getByRole("button")).toHaveCount(3, { timeout: 15_000 });
        for (const btn of await group(page).getByRole("button").all()) {
          const box = await btn.boundingBox();
          expect(box!.height).toBeGreaterThanOrEqual(44);
          expect(box!.x + box!.width).toBeLessThanOrEqual(vp.size.width);
        }
        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        );
        expect(overflow).toBeLessThanOrEqual(0);
      });
    }
  });
}
