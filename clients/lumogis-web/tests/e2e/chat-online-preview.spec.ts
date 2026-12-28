// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1127 — an online question with names and numbers hidden, in a real browser at desktop and
// phone width: nothing is sent before Send, the text on screen is the text that is sent, the
// panel works by keyboard, fits the screen, and "See what was sent" works after a reload.
//
// The models, `/api/v1/chat/cleaned*` and the conversation are MOCKED: which names are hidden and
// what stays home is decided in Core and proven in `orchestrator/tests/test_cleaned_question.py`
// and `tests/integration/test_cleaned_question_live.py`. This spec claims only what the page
// shows and which requests it sends.
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials).

import AxeBuilder from "@axe-core/playwright";
import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const CHAT = "6f1f3a5e-0000-4000-8000-000000001127";
const NAME = "Mia Kohl";
const LABEL = "[PERSON_1]";
const EXTRACT = `The heating was serviced for ${NAME} in March. The next service is due in twelve months.`;
const LOCAL_ROUTE = { path: "local", auto: true, model: "llama", reasons: [], kept_local_sent: false };

const json = (route: Route, body: unknown, status = 200): Promise<void> =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

const row = (seq: number, role: string, content: string, extra: object = {}): Record<string, unknown> => ({
  message_id: `6f1f3a5e-0000-4000-8000-00000000000${seq}`,
  seq,
  role,
  content,
  status: "complete",
  created_at: "2026-12-23T10:00:00Z",
  model: null,
  ...extra,
});

class Mock {
  /** What the online model got. */
  recorder: string[] = [];
  requests: string[] = [];
  shown = false;
  rows = [
    row(1, "user", `When is the heating service for ${NAME} due?`),
    row(2, "assistant", "I can't tell.", { model: "llama", route: LOCAL_ROUTE }),
  ];

  preview() {
    const clean = (t: string): string => (this.shown ? t : t.replaceAll(NAME, LABEL));
    const parts = [
      { id: "extract-1", kind: "extract", role: "user", source: "heating.pdf", text: clean(EXTRACT) },
      { id: "question", kind: "question", role: "user", source: null, text: clean(String(this.rows[0]!.content)) },
    ];
    return {
      id: "p1",
      model: "claude",
      digest: (this.shown ? "b" : "a").repeat(64),
      system: "Answer one question. Keep the labels in square brackets.",
      text: `From heating.pdf:\n${parts[0]!.text}\n\nQuestion:\n${parts[1]!.text}`,
      hidden_items: this.shown ? 0 : 1,
      expires_in_s: 1800,
      parts,
      items: [{ label: LABEL, value: NAME, type: "PERSON", unsure: false, can_show: true, shown: this.shown }],
    };
  }

  cleaned(route: Route): Promise<void> {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace("/api/v1/chat/cleaned", "");
    this.requests.push(`${req.method()} ${path}`);
    const body = req.postData() ? (req.postDataJSON() as Record<string, unknown>) : {};
    if (path.startsWith("/sent/")) {
      return json(route, {
        model: "claude",
        sent_at: "2026-12-23T10:01:00Z",
        system: this.preview().system,
        text: this.recorder[0],
        items: [{ label: LABEL, value: NAME, type: "PERSON" }],
      });
    }
    if (req.method() === "DELETE") return route.fulfill({ status: 204 });
    if (path.endsWith("/send")) {
      const preview = this.preview();
      if (body.digest !== preview.digest) return json(route, { detail: { error: "cleaned_text_changed" } }, 409);
      this.recorder.push(preview.text);
      const online = { path: "cleaned", auto: false, model: "claude", reasons: [], kept_local_sent: false, hidden_items: preview.hidden_items };
      const text = `${NAME}'s service is due next March.`;
      this.rows = [
        { ...row(3, "user", String(this.rows[0]!.content)), message_id: body.user_message_id },
        row(4, "assistant", text, { model: "claude", route: online }),
      ];
      const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "claude" };
      const events = [
        {
          ...base,
          choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }],
          lumogis: {
            conversation: {
              conversation_id: CHAT,
              user_message_id: body.user_message_id,
              assistant_message_id: this.rows[1]!.message_id,
            },
            route: { ...online, reasons: ["approved_cleaned"] },
          },
        },
        { ...base, choices: [{ index: 0, delta: { content: text }, finish_reason: null }] },
        { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
      ];
      return route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join(""),
      });
    }
    if (req.method() === "PATCH") this.shown = (body.show as string[]).includes(LABEL);
    return json(route, { state: "ready", reason: null, left_out: [], preview: this.preview() });
  }
}

async function openChat(page: Page, mock: Mock): Promise<void> {
  await page.route("**/api/v1/models", (r) =>
    json(r, {
      models: [
        { id: "auto", label: "Auto", enabled: true, is_local: false, provider: "lumogis", accepts_images: true },
        { id: "llama", label: "Llama", enabled: true, is_local: true, provider: "ollama", accepts_images: true },
        {
          id: "claude",
          label: "Claude",
          enabled: false,
          disabled_reason: "privacy_mode",
          is_local: false,
          provider: "anthropic",
          accepts_images: true,
        },
      ],
      default_model_id: "auto",
      auto_can_go_online: false,
      cleaned_models: ["claude"],
    }),
  );
  await page.route("**/api/v1/chat/completions", (r) => {
    mock.requests.push("RAW");
    return json(r, {}, 500);
  });
  await page.route("**/api/v1/chat/followups", (r) => json(r, { suggestions: [], skipped: null }));
  await page.route(/\/api\/v1\/chat\/cleaned(\/.*)?$/, (r) => mock.cleaned(r));
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (r) =>
    r.request().method() === "GET"
      ? json(r, {
          conversation_id: CHAT,
          title: "Heating",
          summary: "",
          topics: [],
          entities: [],
          ended_at: "2026-12-23T10:00:00Z",
          scope: "personal",
          messages: mock.rows,
          model: "auto",
          read_only: false,
          share_status: "personal",
          is_owner: true,
          can_share: false,
          shared_summary: null,
        })
      : json(r, {}, 202),
  );
  await loginWithSmokeCredentials(page);
  await page.goto(`/chat/${CHAT}`);
  await expect(page.getByLabel("assistant message").first()).toContainText("I can't tell.", { timeout: 30_000 });
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1127 ask online, names and numbers hidden (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("nothing is sent before Send; then exactly the text on screen; it can be read again later", async ({ page }) => {
      const mock = new Mock();
      await openChat(page, mock);
      await page.getByRole("button", { name: "Ask online" }).click();
      const panel = page.getByTestId("online-preview");
      const send = panel.getByRole("button", { name: "Send to Claude" });
      await expect(send).toBeInViewport();
      await expect(panel.getByTestId("part-question")).toContainText(LABEL);
      await expect(panel).toContainText("heating.pdf");
      expect(mock.requests).toEqual(["POST "]);
      expect(mock.recorder).toEqual([]);

      const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(wide).toBeLessThanOrEqual(0);
      const axe = await new AxeBuilder({ page }).include('[data-testid="online-preview"]').analyze();
      expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" ")}`)).toEqual([]);

      const seen = await panel.getByTestId("exact-text").textContent();
      expect(seen).not.toContain("Mia");
      await send.click();
      const answer = page.getByLabel("assistant message").last();
      await expect(answer).toContainText(`${NAME}'s service is due next March.`);
      await expect(answer.getByTestId("answer-line")).toContainText("Online, 1 item hidden");
      expect(mock.recorder).toEqual([seen]);
      expect(mock.requests).toEqual(["POST ", "POST /p1/send"]);

      await page.reload();
      await expect(page.getByTestId("answer-line")).toContainText("Online, 1 item hidden", { timeout: 30_000 });
      await page.getByRole("button", { name: "See what was sent" }).click();
      await expect(page.getByTestId("sent-text-body")).toHaveText(String(seen), { useInnerText: false });
    });

    test("by keyboard: show a name, hide it again, and Escape keeps the answer from home", async ({ page }) => {
      const mock = new Mock();
      await openChat(page, mock);
      await page.getByRole("button", { name: "Ask online" }).focus();
      await page.keyboard.press("Enter");
      const panel = page.getByTestId("online-preview");
      await panel.getByRole("button", { name: `Show ${NAME}` }).focus();
      await page.keyboard.press("Enter");
      await expect(panel.getByTestId("part-question")).toContainText(NAME);
      await panel.getByLabel("Hide another word").focus();
      await page.keyboard.type("Kohl");
      await page.keyboard.press("Enter");
      await expect(panel.getByTestId("part-question")).toContainText(LABEL);
      await page.keyboard.press("Escape");
      await expect(panel).toHaveCount(0);
      await expect(page.getByLabel("assistant message").last()).toContainText("I can't tell.");
      expect(mock.recorder).toEqual([]);
      expect(mock.requests).not.toContain("RAW");
    });
  });
}
