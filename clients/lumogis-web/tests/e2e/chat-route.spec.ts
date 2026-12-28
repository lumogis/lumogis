// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-878 — chat "Auto" and where each answer was made, in a real browser at desktop and phone
// width: Auto in the picker, the answer line under an answer (the house or cloud moved there
// from the header, LUM-1037), the "More actions" words, "Ask
// online" (shown only when online is allowed), the one-line warning when a photo goes to an
// online model picked by name, and a reopened Auto chat staying on Auto.
//
// `/api/v1/models`, `/api/v1/chat/completions`, `/api/v1/chat/attachments*` and
// `/api/v1/conversations/*` are MOCKED. The route (which path, which model, why) is computed on
// the server, so this spec does NOT claim it (vacuous-test principle): the first chunk replays
// `tests/fixtures/chat-route-first-chunk.json`, which `orchestrator/tests/test_chat_route_api.py`
// checks against what the real route sends. The decision itself, the labels, the tool guard and
// the saved route columns are proven in `test_routing.py`, `test_chat_route_api.py` and
// `tests/integration/test_chat_route_live.py`. This spec asserts only what the page shows for
// the fields Core sends and which request it sends back.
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
const RECORDED = JSON.parse(readFileSync(resolve(here, "../fixtures/chat-route-first-chunk.json"), "utf8")) as {
  lumogis: { route: Record<string, unknown> };
};
const LOCAL_ROUTE = RECORDED.lumogis.route;
const CLOUD_ROUTE = { path: "cloud", auto: true, model: "mock-cloud", reasons: ["ask_online"], kept_local_sent: false };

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

const AUTO = { id: "auto", label: "Auto", enabled: true, is_local: false, provider: "lumogis", accepts_images: true };
const LOCAL = { id: "llama", label: "Llama", enabled: true, is_local: true, provider: "ollama", accepts_images: true };
const CLOUD = { id: "mock-cloud", label: "Claude", enabled: true, is_local: false, provider: "anthropic", accepts_images: true };

interface Row {
  message_id: string;
  seq: number;
  role: "user" | "assistant";
  content: string;
  status: "complete";
  created_at: string;
  model: string | null;
  route?: Record<string, unknown> | null;
}

class Mock {
  id = "";
  rows: Row[] = [];
  bodies: Array<Record<string, unknown>> = [];
  canGoOnline = true;
  chatModel = "auto";
  attachments = 0;

  models(route: Route): Promise<void> {
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ models: [AUTO, LOCAL, CLOUD], default_model_id: "auto", auto_can_go_online: this.canGoOnline }),
    });
  }

  turn(route: Route): Promise<void> {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    this.bodies.push(body);
    this.id = body.conversation_id as string;
    const userId = body.user_message_id as string;
    const assistantId = `a-${this.bodies.length}`;
    const online = body.route_hint === "cloud";
    const routeOut = online ? CLOUD_ROUTE : LOCAL_ROUTE;
    const wire = body.messages as Array<{ content: string }>;
    const mk = (role: Row["role"], id: string, content: string, extra: Partial<Row> = {}): Row => ({
      message_id: id,
      seq: this.rows.length + 1,
      role,
      content,
      status: "complete",
      created_at: "2026-12-14T10:00:00Z",
      model: role === "assistant" ? String(routeOut.model) : null,
      ...extra,
    });
    // A new version (Ask online): the shown path is the new question and answer only.
    if (body.replaces_message_id) this.rows = [];
    this.rows.push(mk("user", userId, wire[wire.length - 1]!.content));
    // A saved answer has no reasons (they are not stored).
    this.rows.push(mk("assistant", assistantId, online ? "Online answer." : "Local answer.", { route: { ...routeOut, reasons: [] } }));
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: String(routeOut.model) };
    const first = {
      ...base,
      choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }],
      lumogis: {
        conversation: { conversation_id: this.id, user_message_id: userId, assistant_message_id: assistantId },
        route: routeOut,
      },
    };
    const events = [
      first,
      { ...base, choices: [{ index: 0, delta: { content: online ? "Online answer." : "Local answer." }, finish_reason: null }] },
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
      model: this.chatModel,
      read_only: false,
      share_status: "personal",
      is_owner: true,
      can_share: false,
      shared_summary: null,
    };
  }
}

async function setup(page: Page, mock: Mock): Promise<void> {
  await page.route("**/api/v1/models", (route) => mock.models(route));
  await page.route("**/api/v1/chat/completions", (route) => mock.turn(route));
  await page.route("**/api/v1/chat/followups", (r) =>
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ suggestions: [], skipped: null }) }),
  );
  await page.route("**/api/v1/ingest/limits", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(LIMITS) }),
  );
  await page.route(/\/api\/v1\/chat\/attachments(\?.*)?$/, (route) => {
    mock.attachments += 1;
    return route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({
        attachment_id: `att-${mock.attachments}`,
        filename: "photo.png",
        kind: "image",
        mime_type: "image/png",
        size_bytes: 12,
        status: "ready",
        error: null,
        has_text: false,
        text_truncated: false,
        ocr_pages_skipped: 0,
        pages_read_limit: null,
      }),
    });
  });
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

async function ask(page: Page, text: string): Promise<void> {
  await page.getByLabel("Message", { exact: true }).fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

const png = () => ({
  name: "photo.png",
  mimeType: "image/png",
  buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64"),
});

for (const vp of VIEWPORTS) {
  test.describe(`LUM-878 Auto and where answers are made (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("R1: Auto is first and chosen; a local answer shows the house, its words, and Ask online", async ({ page }) => {
      const mock = new Mock();
      await setup(page, mock);
      await openFreshChat(page);
      const picker = page.getByRole("combobox", { name: "Model" });
      await expect(picker).toHaveValue("auto");
      await expect(picker.locator("option").first()).toHaveText("Auto");

      await ask(page, "What is my balance?");
      const bubble = page.getByLabel("assistant message").first();
      await expect(bubble).toContainText("Local answer.", { timeout: 15_000 });
      await expect(bubble.getByTestId("answer-line")).toHaveAttribute("data-path", "local");
      await expect(bubble.getByTestId("answer-line")).toContainText("At home");
      await bubble.getByRole("button", { name: "More actions" }).click();
      await expect(page.getByTestId("answer-model")).toHaveText("Answered on this computer · Llama");
      await page.keyboard.press("Escape");

      await bubble.getByRole("button", { name: "Ask online" }).click();
      await expect(page.getByLabel("assistant message").last()).toContainText("Online answer.", { timeout: 15_000 });
      const sent = mock.bodies[mock.bodies.length - 1]!;
      expect(sent.model).toBe("auto");
      expect(sent.route_hint).toBe("cloud");
      expect(typeof sent.replaces_message_id).toBe("string");
      const onlineLine = page.getByLabel("assistant message").last().getByTestId("answer-line");
      await expect(onlineLine).toHaveAttribute("data-path", "cloud");
      await expect(onlineLine).toContainText(/online/i);
      // The picker stays on Auto.
      await expect(picker).toHaveValue("auto");
    });

    test("R2: no Ask online when online is not allowed", async ({ page }) => {
      const mock = new Mock();
      mock.canGoOnline = false;
      await setup(page, mock);
      await openFreshChat(page);
      await ask(page, "What is my balance?");
      const bubble = page.getByLabel("assistant message").first();
      await expect(bubble).toContainText("Local answer.", { timeout: 15_000 });
      await expect(bubble.getByTestId("answer-line")).toHaveAttribute("data-path", "local");
      await expect(bubble.getByTestId("answer-line")).toContainText("At home");
      await expect(bubble.getByRole("button", { name: "Ask online" })).toHaveCount(0);
    });

    test("R3: a photo with an online model picked by name shows the one-line warning; Auto does not", async ({ page }) => {
      const mock = new Mock();
      await setup(page, mock);
      await openFreshChat(page);
      await page.getByTestId("chat-attach-input").setInputFiles(png());
      await expect(page.getByTestId("attachment-chip").first()).toBeVisible({ timeout: 10_000 });
      await expect(page.getByTestId("online-photo-warning")).toHaveCount(0);
      await page.getByRole("combobox", { name: "Model" }).selectOption("mock-cloud");
      await expect(page.getByTestId("online-photo-warning")).toHaveText("Claude will see this photo.");
    });

    test("R4: a reopened Auto chat shows Auto in the chip and the saved answer's house", async ({ page }) => {
      const mock = new Mock();
      mock.id = "6f1f3a5e-0000-4000-8000-000000000878";
      mock.rows = [
        { message_id: "u-1", seq: 1, role: "user", content: "Hi", status: "complete", created_at: "2026-12-14T10:00:00Z", model: null },
        {
          message_id: "a-1",
          seq: 2,
          role: "assistant",
          content: "Hello from here.",
          status: "complete",
          created_at: "2026-12-14T10:00:00Z",
          model: "llama",
          route: { path: "local", auto: true, model: "llama", reasons: [], kept_local_sent: false },
        },
      ];
      await setup(page, mock);
      await loginWithSmokeCredentials(page);
      await page.goto(`/chat/${mock.id}`);
      await expect(page.getByLabel("assistant message").first()).toContainText("Hello from here.", { timeout: 30_000 });
      await expect(page.getByRole("combobox", { name: "Model" })).toHaveValue("auto");
      const savedLine = page.getByLabel("assistant message").first().getByTestId("answer-line");
      await expect(savedLine).toHaveAttribute("data-path", "local");
      await expect(savedLine).toContainText("At home");
    });
  });
}
