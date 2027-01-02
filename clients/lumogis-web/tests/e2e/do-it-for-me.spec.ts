// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1212 — "do it for me" in chat in a real browser at desktop and phone width: a reminder
// from a letter up to the Reminders page, list items, and a note.
//
// The chat stream, the saved chat and the routes a press writes to are MOCKED. What Lumogis
// prepares from a message and its source, and that Core writes nothing itself, are proven in
// `orchestrator/tests/test_chat_actions.py` and `test_api_v1_chat_actions.py`. This spec
// asserts only what the page shows for the card Core sends and which requests a press makes.
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials).

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";

import { expectNoPageHorizontalOverflow } from "./layout";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "desktop", size: { width: 1280, height: 800 } },
  { label: "phone", size: { width: 390, height: 844 } },
] as const;

const REMINDER = {
  kind: "reminder",
  source: { kind: "document", title: "School letter.pdf", document_id: 7, quote: "The Science Centre trip is on Thursday 18 March." },
  state: "open",
  draft: {
    kind: "draft",
    id: "33333333-3333-4333-8333-333333333333",
    text: "Science Centre trip",
    date: "2027-03-16",
    time: "09:00",
    repeat: "none",
    every: 1,
    weekdays: [],
    timezone: "Australia/Brisbane",
    when: "Tuesday 16 March 2027 at 9:00",
    unsure: false,
  },
};
const LIST = {
  kind: "list",
  source: { kind: "document", title: "Ricotta pancakes", document_id: 8 },
  state: "open",
  list_id: "todo.shopping",
  lists: [{ id: "todo.shopping", name: "Shopping" }],
  items: ["250 g ricotta", "2 lemons", "Vanilla extract"],
  left_out: ["eggs", "flour"],
};
const NOTE = {
  kind: "note",
  source: { kind: "document", title: "Aqualine invoice", document_id: 9 },
  state: "open",
  id: "44444444-4444-4444-8444-444444444444",
  title: "Plumber",
  text: "Aqualine Plumbing\n0400 000 000",
  lines_dropped: 0,
};

const AUTOMATION = {
  kind: "automation",
  source: { kind: "message", title: "" },
  state: "open",
  id: "55555555-5555-4555-8555-555555555555",
  automation: {
    start: { kind: "time", at: "23:00" },
    weekdays: [],
    actions: [{ domain: "light", service: "turn_off", entity_ids: ["light.kitchen"], data: {} }],
  },
  lines: { when: "Every day at 23:00", does: ["Turn off Kitchen light (Kitchen)"] },
};

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, json: body });

/** Answers one question with `proposal` and keeps the chat as Core would; returns the writes. */
async function mock(page: Page, proposal: object, answer: string): Promise<string[]> {
  const writes: string[] = [];
  const rows: Array<Record<string, unknown>> = [];
  const reminders: unknown[] = [];
  let chatId = "";

  await page.route("**/api/v1/chat/completions", (route) => {
    const body = route.request().postDataJSON() as { conversation_id: string; user_message_id: string; messages: Array<{ content: string }> };
    chatId = body.conversation_id;
    const row = (seq: number, role: string, id: string, content: string, extra: object = {}) => ({
      message_id: id,
      seq,
      role,
      content,
      status: "complete",
      created_at: "2026-12-27T10:00:00Z",
      model: role === "assistant" ? "Lumogis" : null,
      ...extra,
    });
    rows.push(row(1, "user", body.user_message_id, body.messages.at(-1)!.content));
    rows.push(row(2, "assistant", "a-1", answer, { proposal }));
    const chunk = (delta: object, lumogis?: object, finish: string | null = null) =>
      `data: ${JSON.stringify({
        id: "e2e",
        object: "chat.completion.chunk",
        created: 0,
        model: "Lumogis",
        choices: [{ index: 0, delta, finish_reason: finish }],
        ...(lumogis ? { lumogis } : {}),
      })}\n\n`;
    const conversation = { conversation_id: chatId, user_message_id: body.user_message_id, assistant_message_id: "a-1" };
    return route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: [
        chunk({ role: "assistant", content: "" }, { conversation }),
        chunk({}, { proposal }),
        chunk({ content: answer }),
        chunk({}, undefined, "stop"),
        "data: [DONE]\n\n",
      ].join(""),
    });
  });
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (route) => json(route, { conversations: [], next_cursor: null }));
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (route) =>
    json(route, {
      conversation_id: chatId,
      title: "Chat",
      summary: "",
      topics: [],
      entities: [],
      ended_at: "2026-12-27T10:00:00Z",
      scope: "personal",
      messages: rows,
      model: null,
      is_owner: true,
      can_share: false,
    }),
  );
  await page.route("**/api/v1/conversations/*/messages/*/proposal", (route) => {
    const { state } = route.request().postDataJSON() as { state: string };
    writes.push(`state ${state}`);
    // As Core does: the saved chat keeps it, so a reload shows one line.
    for (const row of rows) if (row.proposal) row.proposal = { ...(row.proposal as object), state };
    return json(route, route.request().postDataJSON());
  });
  await page.route("**/api/v1/me/reminders**", (route) => {
    if (route.request().method() === "GET") return json(route, { due: [], coming_up: reminders, paused: [], can_ring: true });
    const sent = route.request().postDataJSON() as Record<string, unknown>;
    const saved = { ...sent, state: "coming_up", when: REMINDER.draft.when, rings_at: null, due_at: null, snoozed_until: null };
    reminders.push(saved);
    writes.push(`reminder ${String(sent.text)} ${String(sent.date)}`);
    return json(route, saved, 201);
  });
  await page.route("**/api/v1/lists/*/items", (route) => {
    writes.push(`item ${(route.request().postDataJSON() as { text: string }).text}`);
    return json(route, { result: "added" });
  });
  await page.route("**/api/v1/house/automations", (route) => {
    writes.push(`automation ${(route.request().postDataJSON() as { id: string }).id}`);
    return json(route, { result: "saved" });
  });
  await page.route("**/api/v1/captures", (route) => {
    writes.push(`note ${(route.request().postDataJSON() as { title: string }).title}`);
    return json(route, { capture_id: "note-1", status: "indexed" }, 201);
  });
  return writes;
}

async function ask(page: Page, text: string): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
  await page.getByLabel("Message", { exact: true }).fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

async function checkCard(page: Page, testId: string): Promise<void> {
  await expectNoPageHorizontalOverflow(page);
  const found = await new AxeBuilder({ page }).include(`[data-testid="${testId}"]`).analyze();
  expect(found.violations.map((v) => v.id)).toEqual([]);
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1212 do it for me (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("a reminder from a letter is set by the press and is on the Reminders page", async ({ page }) => {
      const writes = await mock(page, REMINDER, "I read School letter.pdf. Nothing is set until you press Set reminder below.");
      await ask(page, "Look at the school letter and remind me two days before the trip");
      const card = page.getByTestId("reminder-card");
      await expect(card).toContainText("Tuesday 16 March 2027 at 9:00");
      await expect(page.getByText(`“${REMINDER.source.quote}”`)).toBeVisible();
      await checkCard(page, "reminder-card");
      expect(writes).toEqual([]);
      await card.getByRole("button", { name: "Set reminder" }).click();
      await expect(card).toContainText("Set. Tuesday 16 March 2027");
      await expect.poll(() => writes).toEqual(["reminder Science Centre trip 2027-03-16", "state done"]);
      await card.getByRole("link", { name: "Reminders" }).click();
      await expect(page.getByRole("heading", { level: 1, name: "Reminders" })).toBeVisible();
      await expect(page.getByRole("region", { name: "Coming up" })).toContainText("Science Centre trip");
    });

    test("list items are added by the press, without the unticked one", async ({ page }) => {
      const writes = await mock(page, LIST, "I read Ricotta pancakes. Nothing is added until you press the button below.");
      await ask(page, "Put the ingredients from the pancake recipe on the shopping list");
      const card = page.getByTestId("proposal-list");
      await card.getByRole("checkbox", { name: "Vanilla extract" }).click();
      await checkCard(page, "proposal-list");
      expect(writes).toEqual([]);
      await card.getByRole("button", { name: "Add 2 to Shopping" }).click();
      await expect(card).toContainText("Added to Shopping.");
      await expect.poll(() => writes).toEqual(["item 250 g ricotta", "item 2 lemons", "state done"]);
    });

    test("a note is saved by the press and linked", async ({ page }) => {
      const writes = await mock(page, NOTE, "I read Aqualine invoice. Nothing is saved until you press Save note below.");
      await ask(page, "Make a note of the plumber's phone number from the invoice");
      const card = page.getByTestId("proposal-note");
      await expect(card.getByLabel("Title")).toHaveValue("Plumber");
      await checkCard(page, "proposal-note");
      expect(writes).toEqual([]);
      await card.getByRole("button", { name: "Save note" }).click();
      await expect(card.getByRole("link", { name: "Open the note" })).toBeVisible();
      await expect.poll(() => writes).toEqual(["note Plumber", "state done"]);
    });

    test("an automation is saved by the press and stays saved after a reload (ADR 454)", async ({ page }) => {
      const writes = await mock(page, AUTOMATION, "Here is the automation. Nothing is saved until you press Save automation.");
      await ask(page, "Turn off the kitchen light at 11 every night");
      const card = page.getByTestId("proposal-automation");
      await expect(card).toContainText("Every day at 23:00");
      await expect(card).toContainText("Turn off Kitchen light (Kitchen)");
      await checkCard(page, "proposal-automation");
      expect(writes).toEqual([]);
      await card.getByRole("button", { name: "Save automation" }).click();
      await expect(card).toContainText("Saved.");
      await expect.poll(() => writes).toEqual([`automation ${AUTOMATION.id}`, "state done"]);
      await page.reload();
      await expect(page.getByTestId("proposal-done")).toHaveText("Automation saved");
      await expect(page.getByRole("button", { name: "Save automation" })).toHaveCount(0);
    });
  });
}
