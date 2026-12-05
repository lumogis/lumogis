// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1013 — "how Lumogis answered" in a real browser, at desktop and phone width: the folded
// thinking block, the model label and "Searches and tools used" under an answer, the long-chat
// notice with its carry-over, and the Settings switch that hides the thinking.
//
// `/api/v1/models`, `/api/v1/chat/completions` and `/api/v1/conversations/*` are MOCKED. What the
// server decides is NOT claimed here, and is proven elsewhere:
//   * the server-computed `history_share` / `history_dropped` (Core tests B21-B23b, B22b);
//   * the saved `thinking`, `steps` and `model` columns, and that they stay out of summaries,
//     continue seeds and history (B8, B9, B16-B19, I1-I3);
//   * the summary job and `/continue` with `summary_only` (B24).
// This spec asserts only browser behaviour: what the page shows for the fields Core sends, which
// keys open and close the disclosures, and which request goes out after the carry-over.
//
// `route.fulfill` delivers the whole SSE body at once, so a body that arrives over time (the
// "Thinking…" label while it streams, the status note, the announcer) is NOT here: it is covered
// in Vitest over a controlled ReadableStream (ChatPage.test.tsx, W10).
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials). Joins the
// default `chromium` project in web-e2e.yml (that workflow runs the whole tests/e2e folder).
// Not run in the Ollama-less CI lane by hand; run it per the LUM-994 recipe.

import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const MODELS = [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true }];

const THINKING = "Checking the notes first, then the roof quote.";
const DOCS_STEP = { kind: "documents", label: "Searched your documents", count: 3 };
const TOOL_STEP = { kind: "tool", tool: "search_files", label: "Searched your files", write: false, ran: true };
const SEED_TEXT = "[Prior conversation context]\nSummary: two roof quotes";

interface Row {
  message_id: string;
  seq: number;
  role: "user" | "assistant";
  content: string;
  status: "complete";
  created_at: string;
  model: string | null;
  thinking?: string | null;
  steps?: unknown[] | null;
}

/** A tiny stateful stand-in for Core's saved chat, enough to feed the page's refetches. */
class Chat {
  id = "";
  rows: Row[] = [];
  bodies: Array<Record<string, unknown>> = [];
  next = 0;
  reply = "The roof quote is in your notes.";
  /** Extra `lumogis` fields on the first chunk (e.g. `context`). */
  firstLumogis: Record<string, unknown> = {};
  withThinking = true;
  summarised = 0;
  continues: Array<Record<string, unknown>> = [];

  sse(userId: string, assistantId: string): string {
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "mock-a" };
    const extra = (lumogis: Record<string, unknown>) => ({
      ...base,
      choices: [{ index: 0, delta: {}, finish_reason: null }],
      lumogis,
    });
    const first = {
      ...base,
      choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }],
      lumogis: {
        conversation: { conversation_id: this.id, user_message_id: userId, assistant_message_id: assistantId },
        ...this.firstLumogis,
      },
    };
    const events = [
      first,
      extra({ step: DOCS_STEP }),
      ...(this.withThinking ? [extra({ thinking: THINKING.slice(0, 20) }), extra({ thinking: THINKING.slice(20) })] : []),
      extra({ step: TOOL_STEP }),
      { ...base, choices: [{ index: 0, delta: { content: this.reply }, finish_reason: null }] },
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
    const assistantId = `a-${this.next++}-${userId}`;
    const mk = (role: Row["role"], id: string, content: string): Row => ({
      message_id: id,
      seq: this.rows.length + 1,
      role,
      content,
      status: "complete",
      created_at: "2026-11-25T10:00:00Z",
      model: "mock-a",
    });
    this.rows.push(mk("user", userId, wire[wire.length - 1]!.content));
    const answer = mk("assistant", assistantId, this.reply);
    // The saved copy a refetch returns holds what the stream carried.
    if (this.withThinking) answer.thinking = THINKING;
    answer.steps = [DOCS_STEP, TOOL_STEP];
    this.rows.push(answer);
    return route.fulfill({ status: 200, contentType: "text/event-stream", body: this.sse(userId, assistantId) });
  }

  detail(): Record<string, unknown> {
    return {
      conversation_id: this.id,
      title: "Chat",
      summary: "",
      topics: [],
      entities: [],
      ended_at: "2026-11-25T10:00:00Z",
      scope: "personal",
      messages: this.rows,
      model: "mock-a",
      read_only: false,
      share_status: "personal",
      is_owner: true,
      can_share: false,
      shared_summary: null,
    };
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
  await page.route(/\/api\/v1\/conversations\/[^/?]+\/summarise$/, (route) => {
    chat.summarised += 1;
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ status: "up_to_date" }) });
  });
  await page.route(/\/api\/v1\/conversations\/[^/?]+\/continue$/, (route) => {
    chat.continues.push(route.request().postDataJSON() as Record<string, unknown>);
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ seed_messages: [{ role: "user", content: SEED_TEXT }], conversation_id: null }),
    });
  });
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (route) => {
    if (route.request().method() !== "GET") return route.fulfill({ status: 202, contentType: "application/json", body: "{}" });
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(chat.detail()) });
  });
}

async function waitForChat(page: Page): Promise<void> {
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("combobox", { name: "Model" })).toBeVisible({ timeout: 30_000 });
}

async function openFreshChat(page: Page): Promise<void> {
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
  if (!(await page.getByTestId("chat-home").isVisible().catch(() => false))) {
    await page.getByRole("button", { name: /^(New chat|Start a new chat)$/ }).first().click();
  }
  await waitForChat(page);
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
  test.describe(`LUM-1013 how Lumogis answered (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("P1: a streamed answer's thinking is folded; Enter and Space open and close it; the answer holds none of it", async ({ page }) => {
      const chat = new Chat();
      await setup(page, chat);
      await loginWithSmokeCredentials(page);
      await openFreshChat(page);
      await ask(page, "What does my roof quote say?");

      const bubble = page.getByLabel("assistant message").first();
      await expect(bubble).toContainText(chat.reply, { timeout: 15_000 });
      const toggle = bubble.getByRole("button", { name: "Thought it through" });
      await expect(toggle).toHaveAttribute("aria-expanded", "false");
      await expect(bubble.getByTestId("thinking-text")).toBeHidden();
      // Collapsed: the visible text of the answer holds none of the thinking.
      await expect(bubble).not.toContainText(THINKING, { useInnerText: true });

      await toggle.focus();
      await page.keyboard.press("Enter");
      await expect(toggle).toHaveAttribute("aria-expanded", "true");
      await expect(bubble.getByTestId("thinking-text")).toBeVisible();
      await expect(bubble.getByTestId("thinking-text")).toHaveText(THINKING);

      await page.keyboard.press("Space");
      await expect(toggle).toHaveAttribute("aria-expanded", "false");
      await expect(bubble.getByTestId("thinking-text")).toBeHidden();
    });

    test("P2: a reopened chat shows the model label and the steps list", async ({ page }) => {
      const chat = new Chat();
      chat.id = "6f1f3a5e-0000-4000-8000-000000000001";
      chat.rows = [
        {
          message_id: "u-1",
          seq: 1,
          role: "user",
          content: "What does my roof quote say?",
          status: "complete",
          created_at: "2026-11-25T10:00:00Z",
          model: "mock-a",
        },
        {
          message_id: "a-1",
          seq: 2,
          role: "assistant",
          content: chat.reply,
          status: "complete",
          created_at: "2026-11-25T10:00:00Z",
          model: "mock-a",
          thinking: THINKING,
          steps: [DOCS_STEP, TOOL_STEP],
        },
      ];
      await setup(page, chat);
      await loginWithSmokeCredentials(page);
      await page.goto(`/chat/${chat.id}`);
      await expect(page.getByLabel("assistant message").first()).toContainText(chat.reply, { timeout: 30_000 });

      // LUM-1047: the model's name lives in the answer's "More actions" menu.
      await page.getByLabel("assistant message").first().getByRole("button", { name: "More actions" }).click();
      await expect(page.getByTestId("answer-model")).toHaveText("Answered by Local · Mock A");
      await page.keyboard.press("Escape");
      const steps = page.getByRole("button", { name: "Searches and tools used" });
      await expect(steps).toHaveAttribute("aria-expanded", "false");
      await expect(page.getByTestId("answer-steps")).toBeHidden();
      await steps.click();
      await expect(steps).toHaveAttribute("aria-expanded", "true");
      await expect(page.getByTestId("answer-steps")).toContainText("Searched your documents: 3 found");
      await expect(page.getByTestId("answer-steps")).toContainText("Searched your files");
      await expect(page.getByRole("button", { name: "Thought it through" })).toBeVisible();
    });

    test("P3: a long chat shows the notice; the summary carry-over lands on /chat and the next request starts with the seed", async ({ page }) => {
      const chat = new Chat();
      chat.firstLumogis = { context: { history_dropped: 2, history_share: 1.4 } };
      await setup(page, chat);
      await loginWithSmokeCredentials(page);
      await openFreshChat(page);
      await ask(page, "One more question");
      await expect(page.getByLabel("assistant message").first()).toContainText(chat.reply, { timeout: 15_000 });

      const notice = page.getByTestId("long-chat-notice");
      await expect(notice).toBeVisible();
      await expect(notice).toContainText("This chat is long.");
      await notice.getByRole("button", { name: "Start a new chat with a summary" }).click();

      await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });
      expect(chat.continues).toEqual([{ summary_only: true }]);
      await expect(page.getByText("Prior conversation context")).toBeVisible();
      await expect(page.getByTestId("long-chat-notice")).toHaveCount(0);

      chat.firstLumogis = {};
      await ask(page, "What now?");
      await expect.poll(() => chat.bodies.length).toBe(2);
      const wire = chat.bodies[1]!.messages as Array<{ content: string }>;
      expect(wire[0]!.content).toBe(SEED_TEXT);
      expect(wire[wire.length - 1]!.content).toBe("What now?");
    });

    test("P4: turning off 'Show the model's thinking' in Look and feel hides the block; the label and steps stay", async ({ page }) => {
      const chat = new Chat();
      await setup(page, chat);
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/appearance");
      const sw = page.getByRole("switch", { name: "Show the model's thinking" });
      await expect(sw).toBeChecked({ timeout: 30_000 });
      await sw.click();
      await expect(sw).not.toBeChecked();

      await openFreshChat(page);
      await ask(page, "What does my roof quote say?");
      const bubble = page.getByLabel("assistant message").first();
      await expect(bubble).toContainText(chat.reply, { timeout: 15_000 });
      await expect(page.getByTestId("thinking-block")).toHaveCount(0);
      // LUM-1047: the model's name lives in the answer's "More actions" menu.
      await page.getByLabel("assistant message").first().getByRole("button", { name: "More actions" }).click();
      await expect(page.getByTestId("answer-model")).toHaveText("Answered by Local · Mock A");
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Searches and tools used" }).click();
      await expect(page.getByTestId("answer-steps")).toContainText("Searched your files");
    });
  });
}
