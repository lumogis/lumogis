// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1047 — phone and desktop polish, part A: the app-feel shell, the one-row composer, the
// quiet transcript, the icon row, the top bar and thumbs, at 390x844 (touch) and 1440x900.
//
// This spec asserts LAYOUT FACTS and ACCESSIBLE NAMES in Chromium. Real-phone feel (bounce, the
// keyboard, iOS voices, a paste into a mail client) cannot be shown by emulation and is the
// maintainer's manual proof on an iPhone (LUM-1047 closure). `/api/v1/models`, `/api/v1/me/shell`,
// `/api/v1/conversations*` and the chat route are MOCKED: what Core computes (ratings, order,
// saving) is proved in pytest; this spec asserts what the BROWSER draws and sends.
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials).

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const CHAT = "11111111-1111-4111-8111-111111111111";
const MODELS = [
  { id: "mock-a", label: "Mock A", enabled: true, is_local: true },
  { id: "mock-b", label: "Mock B", enabled: true, is_local: true },
];
const SEEN_NOTE = "lumogis-chat-saved-note-seen";

function msg(seq: number, role: "user" | "assistant", content: string, extra: Record<string, unknown> = {}) {
  return {
    message_id: `00000000-0000-4000-8000-${String(seq).padStart(12, "0")}`,
    seq,
    role,
    content,
    status: "complete",
    created_at: "2026-11-25T10:00:00Z",
    model: "mock-a",
    rating: null,
    ...extra,
  };
}

interface Stub {
  ratingCalls: Array<{ method: string; body: unknown }>;
  messages: ReturnType<typeof msg>[];
  holdStream: boolean;
}

async function setup(
  page: Page,
  opts: { messages?: ReturnType<typeof msg>[]; voice?: boolean; held?: boolean; noteSeen?: boolean } = {},
): Promise<Stub> {
  const stub: Stub = {
    ratingCalls: [],
    messages: opts.messages ?? [msg(1, "user", "What does the roof quote say?"), msg(2, "assistant", "It says 2400 euros.")],
    holdStream: opts.held === true,
  };
  const ok = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });
  // The "Chats are saved" note would add a line under the composer; most tests start with it seen.
  if (opts.noteSeen !== false) await page.addInitScript((key) => localStorage.setItem(key, "1"), SEEN_NOTE);
  await page.route("**/api/v1/models", (r) => r.fulfill(ok({ models: MODELS })));
  await page.route("**/api/v1/me/shell", async (route) => {
    const res = await route.fetch().catch(() => null);
    // VERIFY-PLAN: a response the page dropped (it navigated on) is read as empty, not thrown.
    const real = res && res.ok() ? ((await res.json().catch(() => ({}))) as Record<string, unknown>) : {};
    await route.fulfill(
      ok({
        email_connected: false,
        feeds_on: false,
        paperless_on: false,
        can_act: false,
        pending_approvals: 0,
        online_ai_allowed: false,
        knowledge_graph_on: false,
        ...real,
        voice_available: opts.voice === true,
      }),
    );
  });
  await page.route("**/api/v1/chat/completions", (r) => {
    if (stub.holdStream) return; // the request never answers: the chat stays "streaming"
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "mock-a" };
    const events = [
      { ...base, choices: [{ index: 0, delta: { content: "A temporary answer." }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
    ];
    return r.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join(""),
    });
  });
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (r) => {
    // LUM-1048: the list reads two sections; the household one is empty here.
    if (new URL(r.request().url()).searchParams.get("section") === "household") {
      return r.fulfill(ok({ conversations: [], next_cursor: null, pinned: [] }));
    }
    return r.fulfill(
      ok({
        conversations: [
          { conversation_id: CHAT, title: "Roof quote", summary: "", ended_at: "2026-11-25T10:00:00Z", scope: "personal", message_count: 2, is_owner: true },
        ],
        next_cursor: null,
        pinned: [],
      }),
    );
  });
  await page.route(/\/api\/v1\/conversations\/[^/?]+\/messages\/[^/?]+\/rating$/, (r) => {
    const method = r.request().method();
    stub.ratingCalls.push({ method, body: method === "PUT" ? r.request().postDataJSON() : null });
    const mid = r.request().url().split("/").slice(-2)[0]!;
    // VERIFY-PLAN: updated to match implementation — the page reads the chat again after a
    // rating (ChatPage `rateMessage` invalidates the detail), so the mocked detail keeps the
    // rating the way Core does; without it the re-read cleared the thumb.
    const rating = method === "PUT" ? (r.request().postDataJSON() as { rating: "up" | "down" }).rating : null;
    stub.messages = stub.messages.map((m) => (m.message_id === mid ? { ...m, rating } : m)) as typeof stub.messages;
    if (method === "DELETE") return r.fulfill({ status: 204 });
    return r.fulfill(ok({ message_id: mid, rating }));
  });
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (r) =>
    r.fulfill(
      ok({
        conversation_id: CHAT,
        title: "Roof quote",
        summary: "",
        topics: [],
        entities: [],
        ended_at: "2026-11-25T10:00:00Z",
        scope: "personal",
        messages: stub.messages,
        model: "mock-a",
        read_only: false,
        share_status: "personal",
        is_owner: true,
        can_share: false,
        shared_summary: null,
        pinned: false,
      }),
    ),
  );
  return stub;
}

const form = (page: Page) => page.locator("form[data-slot='chat-composer']");

async function openSaved(page: Page): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto(`/chat/${CHAT}`);
  await expect(page.getByLabel("assistant message").first()).toBeVisible({ timeout: 30_000 });
}

// LUM-1041: follow-up suggestions are on by default; answer them empty so a mocked answer never
// asks the live stack behind this page for a real generation. No assertion depends on them.
test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/chat/followups", (r) =>
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ suggestions: [], skipped: null }) }),
  );
});

test.describe("LUM-1047 chat on a phone (390)", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("emulation is a touch screen, not a mouse (precondition)", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const media = await page.evaluate(() => ({
      coarse: matchMedia("(pointer: coarse)").matches,
      hover: matchMedia("(hover: hover) and (pointer: fine)").matches,
    }));
    expect(media).toEqual({ coarse: true, hover: false });
  });

  test("the shell is fixed and the tab bar stays put after scrolling a long chat", async ({ page }) => {
    const rows = Array.from({ length: 40 }, (_, i) =>
      msg(i + 1, i % 2 === 0 ? "user" : "assistant", `Message number ${i + 1} with a little text to fill the line.`),
    );
    await setup(page, { messages: rows });
    await loginWithSmokeCredentials(page);
    await page.goto(`/chat/${CHAT}`);
    await expect(page.getByLabel("assistant message").first()).toBeVisible({ timeout: 30_000 });
    const position = await page.evaluate(() => getComputedStyle(document.querySelector(".lumogis-shell")!).position);
    expect(position).toBe("fixed");
    const tab = page.locator(".lumogis-shell__bottom");
    const before = (await tab.boundingBox())!.y;
    await page.getByRole("region", { name: /conversation transcript/i }).evaluate((el) => el.scrollTo(0, el.scrollHeight));
    const after = (await tab.boundingBox())!.y;
    expect(Math.abs(after - before)).toBeLessThanOrEqual(1);
  });

  test("opening the Chats sheet does not move the shell", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const shell = page.locator(".lumogis-shell");
    const rect = async () => (await shell.boundingBox())!;
    const first = await rect();
    await page.getByRole("button", { name: "Chats", exact: true }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    const open = await rect();
    expect(Math.abs(open.y - first.y)).toBeLessThanOrEqual(1);
    expect(Math.abs(open.height - first.height)).toBeLessThanOrEqual(1);
    await page.keyboard.press("Escape");
    const closed = await rect();
    expect(Math.abs(closed.y - first.y)).toBeLessThanOrEqual(1);
  });

  test("composer and tab bar take about a fifth of the screen (goal, no inset)", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const top = (await form(page).boundingBox())!.y;
    const height = await page.evaluate(() => innerHeight);
    expect(height - top).toBeLessThanOrEqual(0.2 * height);
  });

  async function expectOneRow(page: Page, opts: { send: "Send" | "Stop"; minText?: number }): Promise<void> {
    const text = (await form(page).getByRole("textbox").boundingBox())!;
    const send = (await form(page).getByRole("button", { name: opts.send, exact: true }).boundingBox())!;
    const box = (await form(page).boundingBox())!;
    expect(text.width).toBeGreaterThanOrEqual((opts.minText ?? 120) - 1);
    expect(Math.abs(text.y - send.y)).toBeLessThanOrEqual(12);
    expect(box.x + box.width - (send.x + send.width)).toBeLessThanOrEqual(12);
    const vw = await page.evaluate(() => innerWidth);
    for (const b of [text, send]) {
      expect(b.x).toBeGreaterThanOrEqual(0);
      expect(b.x + b.width).toBeLessThanOrEqual(vw);
    }
  }

  test("the composer is one row with all five controls", async ({ page }) => {
    await setup(page, { voice: true });
    await openSaved(page);
    await expect(form(page).getByRole("button", { name: "Dictate" })).toBeVisible();
    await expectOneRow(page, { send: "Send" });
    const chip = (await form(page).getByRole("combobox", { name: "Model" }).boundingBox())!;
    const text = (await form(page).getByRole("textbox").boundingBox())!;
    expect(Math.abs(chip.y - text.y)).toBeLessThanOrEqual(12);
  });

  test("the composer is one row without voice", async ({ page }) => {
    await setup(page, { voice: false });
    await openSaved(page);
    await expect(form(page).getByRole("button", { name: "Dictate" })).toHaveCount(0);
    await expectOneRow(page, { send: "Send", minText: 140 });
  });

  test("the composer is one row in a temporary chat", async ({ page }) => {
    await setup(page);
    await loginWithSmokeCredentials(page);
    await page.goto("/chat/temporary");
    await expect(page.getByTestId("temporary-chat-banner")).toBeVisible({ timeout: 30_000 });
    await expectOneRow(page, { send: "Send" });
  });

  test("Stop sits where Send was while an answer streams", async ({ page }) => {
    await setup(page, { held: true });
    await openSaved(page);
    const sendBefore = (await form(page).getByRole("button", { name: "Send", exact: true }).boundingBox())!;
    const textBefore = (await form(page).getByRole("textbox").boundingBox())!;
    await form(page).getByRole("textbox").fill("A question");
    await form(page).getByRole("button", { name: "Send", exact: true }).click();
    await expect(form(page).getByRole("button", { name: "Stop", exact: true })).toBeVisible();
    const stop = (await form(page).getByRole("button", { name: "Stop", exact: true }).boundingBox())!;
    expect(Math.abs(stop.x + stop.width - (sendBefore.x + sendBefore.width))).toBeLessThanOrEqual(1);
    expect(Math.abs((await form(page).getByRole("textbox").boundingBox())!.x - textBefore.x)).toBeLessThanOrEqual(1);
  });

  test("no keyboard hints on a touch device", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    await expect(page.getByText(/Esc stops an answer/)).toBeHidden();
  });

  test("the model chip has a friendly name and a 16 px native picker", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    await expect(form(page).getByText("Local · Mock A")).toBeVisible();
    const select = form(page).getByRole("combobox", { name: "Model" });
    await expect(select).toBeAttached();
    const size = await select.evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
    expect(size).toBeGreaterThanOrEqual(16);
  });

  test("icons under an answer have names and 44 px targets", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const answer = page.getByLabel("assistant message").last();
    for (const name of ["Copy", "Regenerate", "More actions", "Good answer", "Bad answer"]) {
      const button = answer.getByRole("button", { name, exact: true });
      await expect(button).toBeVisible();
      await expect(button).toHaveAccessibleName(name);
      const box = (await button.boundingBox())!;
      expect(box.width).toBeGreaterThanOrEqual(43.5);
      expect(box.height).toBeGreaterThanOrEqual(43.5);
    }
  });

  test("message headers carry a time and no names", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    for (const article of await page.getByRole("article").all()) {
      await expect(article.locator("header time")).toHaveCount(1);
      await expect(article.locator("header")).not.toContainText(/Lumogis|You/);
    }
  });

  test("a tap under a question does not run a hidden Edit, then a tap on the question shows the row", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const question = page.getByLabel("user message").first();
    const edit = question.getByRole("button", { name: "Edit" });
    const hidden = (await edit.boundingBox())!;
    await page.touchscreen.tap(hidden.x + hidden.width / 2, hidden.y + hidden.height / 2);
    await expect(page.getByRole("textbox", { name: "Edit your question" })).toHaveCount(0);
    await question.getByText("What does the roof quote say?").tap();
    await expect(question.getByTestId("message-actions")).toHaveAttribute("data-revealed", "true");
    await edit.tap();
    await expect(page.getByRole("textbox", { name: "Edit your question" })).toBeVisible();
  });

  test("the top bar has round buttons, all on screen", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    for (const name of ["Chats", "Start a new chat", "Chat options"]) {
      const box = (await page.getByRole("button", { name, exact: true }).boundingBox())!;
      expect(box.y).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(390);
    }
  });

  test("thumbs persist: Good answer saves, tapping it again clears", async ({ page }) => {
    const stub = await setup(page);
    await openSaved(page);
    const good = page.getByLabel("assistant message").last().getByRole("button", { name: "Good answer", exact: true });
    await good.tap();
    await expect(good).toHaveAttribute("aria-pressed", "true");
    expect(stub.ratingCalls[0]).toEqual({ method: "PUT", body: { rating: "up" } });
    await good.tap();
    await expect(good).toHaveAttribute("aria-pressed", "false");
    expect(stub.ratingCalls[1]!.method).toBe("DELETE");
  });

  test("Read aloud is hidden without an on-device voice and uses one when there is one", async ({ page }) => {
    await setup(page);
    await page.addInitScript(() => {
      const spoken: Array<{ localService: boolean | null }> = [];
      (window as unknown as { __spoken: typeof spoken }).__spoken = spoken;
      const remote = { name: "Cloud", lang: "en-GB", localService: false, default: true, voiceURI: "c" };
      const local = { name: "Local", lang: "en-GB", localService: true, default: false, voiceURI: "l" };
      // The voices a page sees: a remote one, plus a local one once sessionStorage says so.
      (window as unknown as { __voices: unknown[] }).__voices =
        sessionStorage.getItem("with-local-voice") === "1" ? [remote, local] : [remote];
      Object.defineProperty(window, "speechSynthesis", {
        configurable: true,
        value: {
          getVoices: () => (window as unknown as { __voices: unknown[] }).__voices,
          speak: (u: { voice: { localService: boolean } | null }) => spoken.push({ localService: u.voice?.localService ?? null }),
          cancel: () => {},
          addEventListener: () => {},
          removeEventListener: () => {},
        },
      });
      (window as unknown as { SpeechSynthesisUtterance: unknown }).SpeechSynthesisUtterance = class {
        voice: unknown = null;
        lang = "";
        constructor(public text: string) {}
      };
    });
    await openSaved(page);
    const answer = page.getByLabel("assistant message").last();
    await expect(answer.getByRole("button", { name: "Read aloud" })).toHaveCount(0);
    await page.evaluate(() => sessionStorage.setItem("with-local-voice", "1"));
    await page.reload();
    await expect(page.getByLabel("assistant message").last().getByRole("button", { name: "Read aloud" })).toBeVisible({ timeout: 20_000 });
  });
});

test.describe("LUM-1047 chat on a desktop (1440)", () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("the composer is two rows and the keyboard hints show", async ({ page }) => {
    await setup(page, { voice: true });
    await openSaved(page);
    const text = (await form(page).getByRole("textbox").boundingBox())!;
    const send = (await form(page).getByRole("button", { name: "Send", exact: true }).boundingBox())!;
    expect(text.y).toBeLessThan(send.y);
    await expect(page.getByText(/Esc stops an answer/)).toBeVisible();
  });

  test("icons under an answer have accessible names", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const answer = page.getByLabel("assistant message").last();
    for (const name of ["Copy", "Regenerate", "More actions", "Good answer", "Bad answer"]) {
      await expect(answer.getByRole("button", { name, exact: true })).toHaveAccessibleName(name);
    }
  });

  test("Rename from Chat options opens the title box with focus", async ({ page }) => {
    // VERIFY-PLAN: the menu closes as the box opens; if the menu handed focus back to its
    // trigger, the box would blur, commit nothing and close before anyone could type.
    await setup(page);
    await openSaved(page);
    await page.getByRole("button", { name: "Chat options", exact: true }).click();
    await page.getByRole("menuitem", { name: "Rename", exact: true }).click();
    const box = page.getByRole("textbox", { name: "Chat title" });
    await expect(box).toBeFocused();
    await page.waitForTimeout(300);
    await expect(box).toBeFocused();
  });

  test("the saved-chats note shows once", async ({ page }) => {
    await setup(page, { noteSeen: false });
    await loginWithSmokeCredentials(page);
    await page.goto("/chat");
    await expect(page.getByText("Chats are saved to your account. Open them on any device.")).toBeVisible({ timeout: 30_000 });
    await form(page).getByRole("textbox").fill("Hello");
    await form(page).getByRole("button", { name: "Send", exact: true }).click();
    await expect(page.getByLabel("assistant message").first()).toBeVisible({ timeout: 15_000 });
    await page.reload();
    await expect(page.getByText("Chats are saved to your account. Open them on any device.")).toHaveCount(0);
  });
});

test.describe("LUM-1047 chat at 320 px", () => {
  test.use({ viewport: { width: 320, height: 640 }, hasTouch: true, isMobile: true });
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("the composer falls back to two rows and Send stays on screen", async ({ page }) => {
    await setup(page, { voice: true });
    await openSaved(page);
    const text = (await form(page).getByRole("textbox").boundingBox())!;
    const send = (await form(page).getByRole("button", { name: "Send", exact: true }).boundingBox())!;
    expect(text.y).toBeLessThan(send.y);
    expect(send.x).toBeGreaterThanOrEqual(0);
    expect(send.x + send.width).toBeLessThanOrEqual(320);
  });
});
