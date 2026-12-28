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
  /** Turn number → a promise the completions route waits for before it answers (a held stream). */
  holds = new Map<number, Promise<void>>();

  /** `long`: the first answer is 30 lines, so the chat is taller than a phone screen. */
  constructor(private readonly long = false) {}

  reply(n: number): string {
    const first = `Answer number ${n} from the mock model.`;
    if (!this.long || n !== 1) return first;
    return [first, ...Array.from({ length: 30 }, (_, i) => `Line ${i + 1} of a long answer.`)].join("\n\n");
  }

  /** Hold turn `n` until the returned function is called. */
  hold(n: number): () => void {
    let release!: () => void;
    this.holds.set(n, new Promise<void>((r) => (release = r)));
    return () => release();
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

  async turn(route: Route): Promise<void> {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    this.bodies.push(body);
    this.id = body.conversation_id as string;
    const wire = body.messages as Array<{ content: string }>;
    const userId = body.user_message_id as string;
    const n = ++this.next;
    await this.holds.get(n);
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

/** `touch`: on a touch phone the composer rests with the model chip visually hidden (attached only). */
async function openFreshChat(page: Page, opts: { touch?: boolean } = {}): Promise<void> {
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
  if (!(await page.getByTestId("chat-home").isVisible().catch(() => false))) {
    await page.getByRole("button", { name: /^(New chat|Start a new chat)$/ }).first().click();
  }
  const model = page.getByRole("combobox", { name: "Model" });
  if (opts.touch) await expect(model).toBeAttached({ timeout: 30_000 });
  else await expect(model).toBeVisible({ timeout: 30_000 });
}

async function ask(page: Page, text: string): Promise<void> {
  await page.getByLabel("Message", { exact: true }).fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

const group = (page: Page) => page.getByRole("group", { name: "Suggested follow-ups" });
const composer = (page: Page) => page.locator("form[data-slot='chat-composer']");
const transcript = (page: Page) => page.getByRole("region", { name: /conversation transcript/i });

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

    if (vp.label === "1280") {
      // LUM-1047 fix pass 2: "click and hold" with a mouse puts the suggestion in the box.
      test("a mouse hold puts the suggestion in the box, focused, and sends nothing", async ({ page }) => {
        const chat = new Chat();
        const fu = { mode: "ok" as FollowUpsMode, calls: 0 };
        await setup(page, chat, fu);
        await loginWithSmokeCredentials(page);
        await openFreshChat(page);
        await ask(page, "When is my home insurance renewal?");
        const btn = group(page).getByRole("button", { name: SUGGESTIONS[1] });
        await expect(btn).toBeVisible({ timeout: 15_000 });
        const b = (await btn.boundingBox())!;
        await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
        await page.mouse.down();
        await page.waitForTimeout(600);
        await expect(btn).toHaveAttribute("data-armed", "true");
        await page.mouse.up();
        const box = page.getByLabel("Message", { exact: true });
        await expect(box).toHaveValue(SUGGESTIONS[1]);
        await expect(box).toBeFocused();
        await expect(group(page)).toHaveCount(0);
        await page.waitForTimeout(300);
        expect(chat.bodies).toHaveLength(1);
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

      // LUM-1047 fix pass 2, G1a — regression guard, not proof: Chromium adds the rows and pins
      // in the same frame; the iPhone check proves the fix on WebKit.
      test("phone: after a tap the new question sits above the typing box", async ({ page }) => {
        const chat = new Chat(true);
        const fu = { mode: "ok" as FollowUpsMode, calls: 0 };
        await setup(page, chat, fu);
        await loginWithSmokeCredentials(page);
        await openFreshChat(page);
        await ask(page, "When is my home insurance renewal?");
        await expect(group(page).getByRole("button")).toHaveCount(3, { timeout: 15_000 });
        const release = chat.hold(2);
        await group(page).getByRole("button", { name: SUGGESTIONS[1] }).click();
        const question = page.getByLabel("user message").filter({ hasText: SUGGESTIONS[1] });
        await expect(question).toBeVisible();
        const expectInView = async () => {
          const q = (await question.boundingBox())!;
          const form = (await composer(page).boundingBox())!;
          const region = (await transcript(page).boundingBox())!;
          expect(q.y + q.height).toBeLessThanOrEqual(form.y + 1);
          expect(q.y).toBeGreaterThanOrEqual(region.y);
        };
        await expectInView(); // while the answer is still on its way
        release();
        await expect(page.getByLabel("assistant message").nth(1)).toContainText(chat.reply(2), { timeout: 15_000 });
        await expectInView();
      });
    }
  });
}

// LUM-1047 fix pass 2, G1c (Thomas's Q4): a finger resting on the screen while an answer streams
// (a few pixels of jitter) must not leave the view detached at the bottom, or the suggestions
// that arrive next go out of view under "Jump to latest".
test.describe("LUM-1047 follow-ups stay in view after a touch while streaming (390, touch)", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("at the bottom, suggestions arriving keep the view pinned (Jump to latest hidden)", async ({ page }) => {
    const chat = new Chat(true);
    const fu = { mode: "ok" as FollowUpsMode, calls: 0 };
    await setup(page, chat, fu);
    await loginWithSmokeCredentials(page);
    await openFreshChat(page, { touch: true });
    await ask(page, "When is my home insurance renewal?");
    await expect(group(page).getByRole("button")).toHaveCount(3, { timeout: 15_000 });
    await expect(page.getByRole("button", { name: "Jump to latest" })).toBeHidden();
    await expect
      .poll(async () => {
        const last = (await group(page).getByRole("button").last().boundingBox())!;
        const form = (await composer(page).boundingBox())!;
        return last.y + last.height - (form.y + 1);
      })
      .toBeLessThanOrEqual(0);
  });

  // Real touch input through CDP, so Chromium derives the pointer events itself.
  test("hold a suggestion: the pencil cue shows, letting go puts it in the box; nothing is sent", async ({ page }) => {
    const chat = new Chat();
    const fu = { mode: "ok" as FollowUpsMode, calls: 0 };
    await setup(page, chat, fu);
    await loginWithSmokeCredentials(page);
    await openFreshChat(page, { touch: true });
    await ask(page, "When is my home insurance renewal?");
    const btn = group(page).getByRole("button", { name: SUGGESTIONS[1] });
    await expect(btn).toBeVisible({ timeout: 15_000 });
    await page.getByLabel("Message", { exact: true }).blur();
    const b = (await btn.boundingBox())!;
    const cdp = await page.context().newCDPSession(page);
    const at = { x: b.x + b.width / 2, y: b.y + b.height / 2 };
    await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [at] });
    await page.waitForTimeout(600);
    await expect(btn).toHaveAttribute("data-armed", "true");
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    const box = page.getByLabel("Message", { exact: true });
    await expect(box).toHaveValue(SUGGESTIONS[1]);
    await expect(group(page)).toHaveCount(0);
    await expect(box).not.toBeFocused();
    await page.waitForTimeout(300);
    expect(chat.bodies).toHaveLength(1);
  });

  test("a 3 px touch jitter during an answer keeps the view pinned", async ({ page }) => {
    const chat = new Chat(true);
    const fu = { mode: "ok" as FollowUpsMode, calls: 0 };
    await setup(page, chat, fu);
    await loginWithSmokeCredentials(page);
    await openFreshChat(page, { touch: true });
    const release = chat.hold(1);
    await ask(page, "When is my home insurance renewal?");
    await expect(page.getByLabel("user message").first()).toBeVisible();
    // Synthetic events, not CDP touch input: Chromium may hold back a touchmove inside its slop.
    await transcript(page).evaluate((el) => {
      const at = (y: number) => [new Touch({ identifier: 1, target: el, clientX: 195, clientY: y })];
      el.dispatchEvent(new TouchEvent("touchstart", { touches: at(400), changedTouches: at(400), bubbles: true }));
      el.dispatchEvent(new TouchEvent("touchmove", { touches: at(403), changedTouches: at(403), bubbles: true }));
      el.dispatchEvent(new TouchEvent("touchend", { touches: [], changedTouches: at(403), bubbles: true }));
    });
    release();
    await expect(group(page).getByRole("button")).toHaveCount(3, { timeout: 15_000 });
    await expect(page.getByRole("button", { name: "Jump to latest" })).toBeHidden();
    await expect
      .poll(async () => {
        const last = (await group(page).getByRole("button").last().boundingBox())!;
        const form = (await composer(page).boundingBox())!;
        return last.y + last.height - (form.y + 1);
      })
      .toBeLessThanOrEqual(0);
  });
});
