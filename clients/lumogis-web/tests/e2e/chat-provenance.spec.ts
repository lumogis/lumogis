// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1037 — the line under an answer ("Claude, online · used 1 household item and 1 of
// yours"), its folded sources grouped Yours / Household, and a name that links to its entry
// page, in a real browser at desktop and phone width.
//
// `/api/v1/models`, `/api/v1/chat/completions` and `/api/v1/conversations/*` are MOCKED. Which
// files are the reader's own or the household's, and which names are entries the reader can
// see, are computed on the server per reader, so this spec does NOT claim them (vacuous-test
// principle): the stream replays `tests/fixtures/chat-provenance-chunks.json`, which
// `orchestrator/tests/test_chat_provenance.py` (B12) checks against what the real route sends;
// the per-reader computation is proven by that file and by
// `orchestrator/tests/integration/test_chat_provenance_live.py`, and where a link lands in the
// text by `tests/features/chat/entryLinks.test.tsx` over `entry-link-cases.json`. This spec
// asserts only what the page shows for the fields Core sends.
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials).

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const here = dirname(fileURLToPath(import.meta.url));
const RECORDED = JSON.parse(readFileSync(resolve(here, "../fixtures/chat-provenance-chunks.json"), "utf8")) as {
  first: { lumogis: { context_citations: Array<Record<string, unknown>>; route: Record<string, unknown> } };
  entities: { lumogis: { entities: Array<{ entity_id: string; text: string }> } };
};
const CITATIONS = RECORDED.first.lumogis.context_citations;
const ROUTE = RECORDED.first.lumogis.route;
const ENTRIES = RECORDED.entities.lumogis.entities;
const ANSWER = "Dr. Meier will call.";

const LIMITS = {
  max_file_bytes: 200 * 1024 * 1024,
  max_image_bytes: 20 * 1024 * 1024,
  max_image_pixels: 40_000_000,
  document_extensions: [".txt", ".pdf", ".md"],
  image_extensions: [".jpg", ".jpeg", ".png", ".webp"],
  image_mime_types: ["image/jpeg", "image/png", "image/webp"],
  ocr_enabled: true,
  max_attachments_per_message: 10,
  chat_ocr_max_pages: 20,
};
const CLAUDE = { id: "claude", label: "Claude", enabled: true, is_local: false, provider: "anthropic", accepts_images: true };

class Mock {
  id = "";
  rows: Array<Record<string, unknown>> = [];

  turn(route: Route): Promise<void> {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    this.id = body.conversation_id as string;
    const userId = body.user_message_id as string;
    const assistantId = "a-1";
    const wire = body.messages as Array<{ content: string }>;
    const stamp = { status: "complete", created_at: "2026-12-14T10:00:00Z" };
    this.rows = [
      { message_id: userId, seq: 1, role: "user", content: wire[wire.length - 1]!.content, model: null, ...stamp },
      {
        message_id: assistantId,
        seq: 2,
        role: "assistant",
        content: ANSWER,
        model: "claude",
        route: { ...ROUTE, reasons: [] },
        source_refs: CITATIONS,
        entity_refs: ENTRIES,
        ...stamp,
      },
    ];
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "claude" };
    const first = {
      ...base,
      choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }],
      lumogis: {
        context_citations: CITATIONS,
        route: ROUTE,
        conversation: { conversation_id: this.id, user_message_id: userId, assistant_message_id: assistantId },
      },
    };
    const events = [
      first,
      { ...base, choices: [{ index: 0, delta: { content: ANSWER }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: null }], lumogis: { entities: ENTRIES } },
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
      ended_at: "2026-12-14T10:00:00Z",
      scope: "personal",
      messages: this.rows,
      model: "claude",
      read_only: false,
      share_status: "personal",
      is_owner: true,
      can_share: false,
      shared_summary: null,
    };
  }
}

async function setup(page: Page, mock: Mock): Promise<void> {
  await page.route("**/api/v1/models", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ models: [CLAUDE], default_model_id: "claude", auto_can_go_online: true }),
    }),
  );
  await page.route("**/api/v1/chat/completions", (route) => mock.turn(route));
  await page.route("**/api/v1/chat/followups", (r) =>
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ suggestions: [], skipped: null }) }),
  );
  await page.route("**/api/v1/ingest/limits", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(LIMITS) }),
  );
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ conversations: [], next_cursor: null }) }),
  );
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (route) => {
    if (route.request().method() !== "GET") return route.fulfill({ status: 202, contentType: "application/json", body: "{}" });
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(mock.detail()) });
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

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1037 answer line and name links (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("P1: the line says where and whose, opens Yours / Household, and the name links to its entry", async ({ page }) => {
      const mock = new Mock();
      await setup(page, mock);
      await openFreshChat(page);
      await page.getByLabel("Message", { exact: true }).fill("Who calls?");
      await page.getByRole("button", { name: "Send" }).click();

      const bubble = page.getByLabel("assistant message").first();
      await expect(bubble).toContainText("will call", { timeout: 15_000 });
      const line = bubble.getByTestId("answer-line");
      await expect(line).toContainText("online · used 1 household item and 1 of yours");
      // The house or cloud no longer sits in the header.
      await expect(bubble.getByTestId("route-icon")).toHaveCount(0);

      // Folded until tapped, then grouped.
      await expect(bubble.getByTestId("chat-sources-yours")).toBeHidden();
      await line.click();
      await expect(bubble.getByTestId("chat-sources-yours")).toContainText("mine.pdf");
      await expect(bubble.getByTestId("chat-sources-household")).toContainText("house.pdf");

      // The line sits below the answer and above the action row.
      const lineBox = await line.boundingBox();
      const answerBox = await bubble.getByText("will call").first().boundingBox();
      const actionsBox = await bubble.getByRole("button", { name: "More actions" }).boundingBox();
      expect(lineBox!.y).toBeGreaterThan(answerBox!.y);
      expect(actionsBox!.y).toBeGreaterThan(lineBox!.y);

      const link = bubble.getByTestId("answer-entry-link");
      await expect(link).toHaveText("Dr. Meier");
      await expect(link).toHaveAttribute("href", `/entities/${ENTRIES[0]!.entity_id}`);
    });
  });
}
