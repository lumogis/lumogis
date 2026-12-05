// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1015 — chat basics in a real browser, at desktop and phone width: copy, Regenerate, Edit
// and resend, Retry without a duplicate question, Esc before the first byte, a cut-off answer
// with Continue, Jump to latest, a table and a code block.
//
// `/api/v1/models`, `/api/v1/chat/completions` and `/api/v1/conversations/*` are MOCKED. What the
// server decides is NOT claimed here: which rows a replace deletes, the counts, scope and the
// saved `cut_off` flag are proved by orchestrator/tests/integration/test_chat_saved_live.py and
// orchestrator/tests/test_chat_saved_turns.py. This spec asserts only browser behaviour: which
// request is sent and what the page shows.
//
// `route.fulfill` delivers the whole SSE body at once, so what needs a body that arrives over
// time is NOT here and is covered in Vitest over a controlled ReadableStream: Esc mid-stream
// (ChatPage.test.tsx), follow-while-streaming (useStickToBottom.test.tsx), the 20 s / 45 s
// watchdog (streamWatchdog.test.ts, ChatPage.test.tsx). The Esc test below is the pre-header
// case only: a request the stub never fulfils.
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials). Not
// run in the Ollama-less CI lane; run it by hand per the LUM-994 recipe.

import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const MODELS = [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true }];

interface Row {
  message_id: string;
  seq: number;
  role: "user" | "assistant";
  content: string;
  status: "complete";
  cut_off?: boolean;
  created_at: string;
  model: string | null;
}

/** A tiny stateful stand-in for Core's saved chat, enough to feed the page's refetches. */
class Chat {
  id = "";
  rows: Row[] = [];
  bodies: Array<Record<string, unknown>> = [];
  next = 0;
  reply = "Hello from the mock model.";
  finish: "stop" | "length" = "stop";
  /** Answer the next completions request with this status instead of a stream. */
  failWith: number | null = null;

  sse(userId: string, assistantId: string): string {
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "mock-a" };
    const first = {
      ...base,
      choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }],
      lumogis: { conversation: { conversation_id: this.id, user_message_id: userId, assistant_message_id: assistantId } },
    };
    const events = [
      first,
      { ...base, choices: [{ index: 0, delta: { content: this.reply }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: this.finish }] },
    ];
    return [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join("");
  }

  turn(route: Route): Promise<void> {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    this.bodies.push(body);
    this.id = body.conversation_id as string;
    if (this.failWith !== null) {
      const status = this.failWith;
      this.failWith = null;
      return route.fulfill({ status, contentType: "application/json", body: JSON.stringify({ detail: { error: "conversation_store_unavailable" } }) });
    }
    const replaces = body.replaces_message_id as string | undefined;
    if (replaces) {
      const at = this.rows.find((r) => r.message_id === replaces)?.seq ?? this.rows.length + 1;
      this.rows = this.rows.filter((r) => r.seq < at);
    }
    const wire = body.messages as Array<{ content: string }>;
    const userId = body.user_message_id as string;
    const assistantId = `a-${this.next++}-${userId}`;
    const mk = (role: Row["role"], id: string, content: string): Row => ({
      message_id: id,
      seq: this.rows.length + 1,
      role,
      content,
      status: "complete",
      created_at: "2026-11-24T10:00:00Z",
      model: "mock-a",
    });
    this.rows.push(mk("user", userId, wire[wire.length - 1]!.content));
    const answer = mk("assistant", assistantId, this.reply);
    if (this.finish === "length") answer.cut_off = true;
    this.rows.push(answer);
    return route.fulfill({ status: 200, contentType: "text/event-stream", body: this.sse(userId, assistantId) });
  }
}

async function setup(page: Page, chat: Chat): Promise<void> {
  await page.route("**/api/v1/models", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ models: MODELS }) }),
  );
  await page.route("**/api/v1/chat/completions", (route) => chat.turn(route));
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ conversations: [], next_cursor: null }) }),
  );
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (route) => {
    if (route.request().method() !== "GET") return route.fulfill({ status: 202, contentType: "application/json", body: "{}" });
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversation_id: chat.id,
        title: "Chat",
        summary: "",
        topics: [],
        entities: [],
        ended_at: "2026-11-24T10:00:00Z",
        scope: "personal",
        messages: chat.rows,
        model: "mock-a",
        read_only: false,
        share_status: "personal",
        is_owner: true,
        can_share: false,
        shared_summary: null,
      }),
    });
  });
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

async function ask(page: Page, text: string): Promise<void> {
  await page.getByLabel("Message", { exact: true }).fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

// LUM-1041: follow-up suggestions are on by default; answer them empty so a mocked answer never
// asks the live stack behind this page for a real generation. No assertion depends on them.
test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/chat/followups", (r) =>
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ suggestions: [], skipped: null }) }),
  );
});

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1015 chat basics (${vp.label})`, () => {
    test.use({ viewport: vp.size, permissions: ["clipboard-read", "clipboard-write"] });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("copy puts the answer's text on the clipboard", async ({ page }) => {
      const chat = new Chat();
      await setup(page, chat);
      await openFreshChat(page);
      await ask(page, "Say hello");
      await expect(page.getByLabel("assistant message").first()).toContainText(chat.reply, { timeout: 15_000 });
      // LUM-1047: your question has a Copy too, so scope to the answer.
      await page.getByLabel("assistant message").last().getByRole("button", { name: "Copy", exact: true }).click();
      // VERIFY-PLAN: updated to match implementation — the rich Copy writes a ClipboardItem
      // asynchronously; read the clipboard only once the button says the write finished.
      await expect(page.getByLabel("assistant message").last().getByRole("button", { name: "Copied", exact: true })).toBeVisible();
      expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(chat.reply);
    });

    // LUM-1047: Copy keeps formatting. The answer is the Markdown reply; the clipboard holds
    // both text/html (headings read as bold paragraphs, as on screen) and the source as text/plain.
    test("copy puts rich text and plain text on the clipboard", async ({ page }) => {
      const chat = new Chat();
      chat.reply = "# Title\n\n- one\n- two";
      await setup(page, chat);
      await openFreshChat(page);
      await ask(page, "Say hello");
      await expect(page.getByLabel("assistant message").first()).toContainText("two", { timeout: 15_000 });
      await page.getByLabel("assistant message").last().getByRole("button", { name: "Copy", exact: true }).click();
      // VERIFY-PLAN: updated to match implementation — the rich Copy writes a ClipboardItem
      // asynchronously; read the clipboard only once the button says the write finished.
      await expect(page.getByLabel("assistant message").last().getByRole("button", { name: "Copied", exact: true })).toBeVisible();
      const clip = await page.evaluate(async () => {
        const [item] = await navigator.clipboard.read();
        return {
          types: item!.types,
          html: await (await item!.getType("text/html")).text(),
          plain: await (await item!.getType("text/plain")).text(),
        };
      });
      expect(clip.types).toEqual(expect.arrayContaining(["text/html", "text/plain"]));
      expect(clip.html).toContain("<strong>Title</strong>");
      expect(clip.html).toContain("<li");
      expect(clip.plain).toBe(chat.reply);
    });

    test("regenerate sends replaces_message_id and shows one answer and one question", async ({ page }) => {
      const chat = new Chat();
      await setup(page, chat);
      await openFreshChat(page);
      await ask(page, "Say hello");
      await expect(page.getByLabel("assistant message").first()).toContainText(chat.reply, { timeout: 15_000 });
      chat.reply = "A second try.";
      await page.getByRole("button", { name: "Regenerate" }).click();
      await expect(page.getByLabel("assistant message")).toContainText("A second try.", { timeout: 15_000 });
      expect(chat.bodies).toHaveLength(2);
      expect(chat.bodies[1]!.replaces_message_id).toBe(chat.bodies[0]!.user_message_id);
      await expect(page.getByLabel("user message")).toHaveCount(1);
    });

    test("edit and resend replaces the question", async ({ page }) => {
      const chat = new Chat();
      await setup(page, chat);
      await openFreshChat(page);
      await ask(page, "Original");
      await expect(page.getByLabel("assistant message").first()).toContainText(chat.reply, { timeout: 15_000 });
      await page.getByRole("button", { name: "Edit" }).click();
      const box = page.locator('[data-slot="edit-question"] textarea');
      await box.fill("Reworded");
      await page.locator('[data-slot="edit-question"]').getByRole("button", { name: "Send" }).click();
      await expect(page.getByLabel("user message")).toContainText("Reworded", { timeout: 15_000 });
      expect(chat.bodies[1]!.replaces_message_id).toBe(chat.bodies[0]!.user_message_id);
    });

    test("Retry after a failed send reuses the question id: one question bubble", async ({ page }) => {
      const chat = new Chat();
      chat.failWith = 503;
      await setup(page, chat);
      await openFreshChat(page);
      await ask(page, "Please save me");
      await expect(page.getByText("Not sent")).toBeVisible({ timeout: 15_000 });
      await page.getByRole("button", { name: "Retry" }).click();
      await expect(page.getByLabel("assistant message").first()).toContainText(chat.reply, { timeout: 15_000 });
      expect(chat.bodies).toHaveLength(2);
      expect(chat.bodies[1]!.user_message_id).toBe(chat.bodies[0]!.user_message_id);
      await expect(page.getByLabel("user message")).toHaveCount(1);
    });

    test("Esc before the first byte aborts the request", async ({ page }) => {
      const chat = new Chat();
      await setup(page, chat);
      let aborted = false;
      await page.route("**/api/v1/chat/completions", () => undefined); // never fulfilled
      page.on("requestfailed", (r) => {
        if (r.url().includes("/api/v1/chat/completions")) aborted = true;
      });
      await openFreshChat(page);
      await ask(page, "Take your time");
      await expect(page.getByRole("button", { name: "Stop" })).toBeVisible({ timeout: 15_000 });
      await page.keyboard.press("Escape");
      await expect.poll(() => aborted, { timeout: 15_000 }).toBe(true);
      await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);
    });

    test("a cut-off answer shows Continue", async ({ page }) => {
      const chat = new Chat();
      chat.finish = "length";
      await setup(page, chat);
      await openFreshChat(page);
      await ask(page, "Write a lot");
      await expect(page.getByTestId("cut-off-badge")).toBeVisible({ timeout: 15_000 });
      await page.getByRole("button", { name: "Continue" }).click();
      await expect.poll(() => chat.bodies.length, { timeout: 15_000 }).toBe(2);
      expect((chat.bodies[1]!.messages as Array<{ content: string }>).at(-1)!.content).toBe("Continue");
    });

    test("a long answer lands at the bottom; scrolling up shows Jump to latest, which works", async ({ page }) => {
      const chat = new Chat();
      chat.reply = Array.from({ length: 80 }, (_, i) => `Paragraph ${i}.`).join("\n\n");
      await setup(page, chat);
      await openFreshChat(page);
      await ask(page, "Long please");
      const region = page.getByRole("region", { name: /conversation transcript/i });
      await expect(region).toContainText("Paragraph 79.", { timeout: 15_000 });
      await region.hover();
      await page.mouse.wheel(0, -2000);
      const jump = page.getByRole("button", { name: "Jump to latest" });
      await expect(jump).toBeVisible();
      await jump.click();
      await expect(jump).toHaveCount(0);
    });

    test("a table and a code block render", async ({ page }) => {
      const chat = new Chat();
      chat.reply = "| Item | Cost |\n|--|--:|\n| Roof | 2,400 |\n\n```python\nprint('hi')\n```";
      await setup(page, chat);
      await openFreshChat(page);
      await ask(page, "Table and code");
      await expect(page.locator("table")).toBeVisible({ timeout: 15_000 });
      await expect(page.locator("pre code")).toContainText("print('hi')");
      await expect(page.getByRole("button", { name: "Copy code" })).toBeVisible();
    });
  });
}
