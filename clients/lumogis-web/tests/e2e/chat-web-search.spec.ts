// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-56 — "Search the web" in a chat, in a real browser, at desktop (1280) and phone (390)
// width: the + menu row (shown because the shell says web search is available), the pill, the
// request body carrying `web_search: true`, and the answer's web step text and outside link.
//
// `/api/v1/me/shell`, `/api/v1/models`, `/api/v1/chat/completions` and `/api/v1/conversations/*`
// are MOCKED. What the server decides is NOT claimed here, and is proven by the backend tests
// (orchestrator/tests/test_web_search_*.py): whether a member may search at their privacy level,
// the query the model writes, the private-words filter, the rate limit, the sanitising of page
// text, which pages reach the model, and the step labels. This spec asserts only browser
// behaviour for the fields Core sends: the row and pill, the flag on the wire, the text and the
// link attributes, and no sideways scroll.
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials).

import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const MODELS = [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true }];
const ANSWER = "The next full moon is on Tuesday.";
const QUERY = "next full moon date";
const PAGE = { url: "https://moon.example.org/calendar", title: "Moon calendar", host: "moon.example.org" };
const WEB_STEP = { kind: "web", label: "Searched the web", query: QUERY, count: 1, ran: true };

/** A tiny stand-in for Core's saved chat, enough to feed the page's refetches. */
class Chat {
  id = "";
  rows: Array<Record<string, unknown>> = [];
  bodies: Array<Record<string, unknown>> = [];

  turn(route: Route): Promise<void> {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    this.bodies.push(body);
    this.id = body.conversation_id as string;
    const wire = body.messages as Array<{ content: string }>;
    const userId = body.user_message_id as string;
    const assistantId = `a-${this.bodies.length}`;
    const when = "2026-12-18T10:00:00Z";
    this.rows.push(
      { message_id: userId, seq: this.rows.length + 1, role: "user", content: wire[wire.length - 1]!.content, status: "complete", created_at: when, model: "mock-a" },
      {
        message_id: assistantId,
        seq: this.rows.length + 2,
        role: "assistant",
        content: ANSWER,
        status: "complete",
        created_at: when,
        model: "mock-a",
        steps: body.web_search === true ? [WEB_STEP] : [],
        source_refs: body.web_search === true ? [{ kind: "web", url: PAGE.url, title: PAGE.title }] : null,
      },
    );
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "mock-a" };
    const events = [
      {
        ...base,
        choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }],
        lumogis: {
          conversation: { conversation_id: this.id, user_message_id: userId, assistant_message_id: assistantId },
          ...(body.web_search === true ? { web_sources: [PAGE] } : {}),
        },
      },
      ...(body.web_search === true
        ? [{ ...base, choices: [{ index: 0, delta: {}, finish_reason: null }], lumogis: { step: WEB_STEP } }]
        : []),
      { ...base, choices: [{ index: 0, delta: { content: ANSWER }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
    ];
    const sse = [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join("");
    return route.fulfill({ status: 200, contentType: "text/event-stream", body: sse });
  }

  detail(): Record<string, unknown> {
    return {
      conversation_id: this.id,
      title: "Chat",
      summary: "",
      topics: [],
      entities: [],
      ended_at: "2026-12-18T10:00:00Z",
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

async function setup(page: Page, chat: Chat, webSearchAvailable: boolean): Promise<void> {
  await page.route("**/api/v1/me/shell", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        email_connected: false,
        can_act: false,
        pending_approvals: 0,
        voice_available: false,
        online_ai_allowed: false,
        knowledge_graph_on: false,
        web_search_available: webSearchAvailable,
        calendar_on: false,
        feeds_on: false,
        paperless_on: false,
        mailbox_count: 0,
        account_label: null,
      }),
    }),
  );
  await page.route("**/api/v1/models", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ models: MODELS }) }),
  );
  await page.route("**/api/v1/chat/completions", (route) => chat.turn(route));
  await page.route("**/api/v1/chat/followups", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ suggestions: [], skipped: null }) }),
  );
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ conversations: [], next_cursor: null }) }),
  );
  await page.route(/\/api\/v1\/conversations\/[^/?]+\/summarise$/, (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ status: "up_to_date" }) }),
  );
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (route) => {
    if (route.request().method() !== "GET") return route.fulfill({ status: 202, contentType: "application/json", body: "{}" });
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(chat.detail()) });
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

/** The row is a menu checkbox with a mouse and a switch in the phone sheet; either way it is named. */
function webRow(page: Page) {
  return page.getByRole("menuitemcheckbox", { name: /Search the web/ }).or(page.getByRole("switch", { name: /Search the web/ }));
}

async function ask(page: Page, text: string): Promise<void> {
  await page.getByLabel("Message", { exact: true }).fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

async function noSidewaysScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-56 search the web in chat (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("the row turns on a pill, the request carries web_search: true, and the answer shows its step and an outside link", async ({ page }) => {
      const chat = new Chat();
      await setup(page, chat, true);
      await loginWithSmokeCredentials(page);
      await openFreshChat(page);

      await page.getByRole("button", { name: "Attach a file or photo" }).click();
      const row = webRow(page);
      await expect(row).toBeVisible();
      await expect(row).toContainText("Sends a few words from your message to public search engines.");
      await row.click();
      const pill = page.getByTestId("composer-web-search-pill");
      await expect(pill).toContainText("Web search on");
      await noSidewaysScroll(page);

      await ask(page, "When is the next full moon?");
      const bubble = page.getByLabel("assistant message").first();
      await expect(bubble).toContainText(ANSWER, { timeout: 15_000 });
      expect(chat.bodies[0]!.web_search).toBe(true);

      await page.getByRole("button", { name: "Searches and tools used" }).click();
      await expect(page.getByTestId("answer-steps")).toContainText(`Searched the web for "${QUERY}": 1 used`);

      const sourcesButton = bubble.getByTestId("answer-line");
      await sourcesButton.click();
      const link = page.getByTestId("chat-sources-web").getByRole("link", { name: PAGE.title });
      await expect(link).toHaveAttribute("href", PAGE.url);
      await expect(link).toHaveAttribute("target", "_blank");
      await expect(link).toHaveAttribute("rel", /noopener/);
      await noSidewaysScroll(page);

      // Still on for the chat: the pill is there for the next question, and its X turns it off.
      await pill.getByRole("button", { name: "Turn off web search for this chat" }).click();
      await expect(pill).toHaveCount(0);
    });

    test("without web search available the row is not offered", async ({ page }) => {
      const chat = new Chat();
      await setup(page, chat, false);
      await loginWithSmokeCredentials(page);
      await openFreshChat(page);
      await page.getByRole("button", { name: "Attach a file or photo" }).click();
      await expect(page.getByRole("menuitem", { name: "Photos" }).or(page.getByRole("button", { name: "Photos" }))).toBeVisible();
      await expect(webRow(page)).toHaveCount(0);
      await expect(page.getByTestId("composer-web-search-pill")).toHaveCount(0);
    });
  });
}
