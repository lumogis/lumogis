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
//
// LUM-1047 fix pass (after the iPhone check): on a phone the composer RESTS as one row (+, text,
// Dictate, Send; the model chip visually hidden) and OPENS to two rows with the full model name
// while the text box or the model select has focus, while there is text, or on a model error
// (`form[data-state]`). The transcript re-pins when its own height shrinks (a viewport resize
// here stands in for the iOS keyboard; Chromium's resize is not the iOS keyboard), an empty chat
// puts the box at the bottom with one mount across the first send, Jump to latest is a round
// icon button, and the focus glow is for fine pointers only.

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const CHAT = "11111111-1111-4111-8111-111111111111";
const MODELS = [
  { id: "mock-a", label: "Mock A", enabled: true, is_local: true },
  { id: "mock-b", label: "Mock B", enabled: true, is_local: true },
];
const SEEN_NOTE = "lumogis-chat-saved-note-seen";
/** `REST_DELAY_MS` in `src/components/ChatComposer.tsx` (not imported: that module pulls in React). */
const REST_DELAY_MS = 350;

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
  opts: {
    messages?: ReturnType<typeof msg>[];
    voice?: boolean;
    held?: boolean;
    noteSeen?: boolean;
    models?: Array<Record<string, unknown>>;
  } = {},
): Promise<Stub> {
  const stub: Stub = {
    ratingCalls: [],
    messages: opts.messages ?? [msg(1, "user", "What does the roof quote say?"), msg(2, "assistant", "It says 2400 euros.")],
    holdStream: opts.held === true,
  };
  const ok = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });
  // The "Chats are saved" note would add a line under the composer; most tests start with it seen.
  if (opts.noteSeen !== false) await page.addInitScript((key) => localStorage.setItem(key, "1"), SEEN_NOTE);
  await page.route("**/api/v1/models", (r) => r.fulfill(ok({ models: opts.models ?? MODELS })));
  await page.route("**/api/v1/me/shell", async (route) => {
    const res = await route.fetch().catch(() => null);
    // VERIFY-PLAN: a response the page dropped (it navigated on) is read as empty, not thrown.
    const real = res && res.ok() ? ((await res.json().catch(() => ({}))) as Record<string, unknown>) : {};
    await route.fulfill(
      ok({
        email_connected: false,
        calendar_on: false,
        feeds_on: false,
        paperless_on: false,
        can_act: false,
        pending_approvals: 0,
        online_ai_allowed: false,
        knowledge_graph_on: false,
        web_search_available: false,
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
/** The chip's visible name (the <select>'s options carry the same text, so not getByText). */
const chipName = (page: Page) => page.getByTestId("composer-model").locator("span.truncate");

async function openSaved(page: Page): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto(`/chat/${CHAT}`);
  await expect(page.getByLabel("assistant message").first()).toBeVisible({ timeout: 30_000 });
}

/**
 * Wait until the composer stops moving. Shell content that arrives after load (a banner above the
 * top bar) can shift the page; measuring the text box and Send in two calls across that shift
 * compares two layouts (LUM-1047 fix pass, seen in the temporary chat).
 */
async function stable(page: Page): Promise<void> {
  let last = "";
  await expect
    .poll(async () => {
      const b = await form(page).boundingBox();
      const now = b ? `${Math.round(b.x)},${Math.round(b.y)},${Math.round(b.width)},${Math.round(b.height)}` : "";
      const same = now !== "" && now === last;
      last = now;
      return same;
    }, { intervals: [150] })
    .toBe(true);
}

async function expectOneRow(page: Page, opts: { send: "Send" | "Stop"; minText?: number }): Promise<void> {
  await stable(page);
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

/** The open composer: the text across the top, the controls under it, Send at the right edge. */
async function expectOpen(page: Page): Promise<void> {
  await expect(form(page)).toHaveAttribute("data-state", "open");
  await stable(page);
  const text = (await form(page).getByRole("textbox").boundingBox())!;
  const send = (await form(page).getByRole("button", { name: "Send", exact: true }).boundingBox())!;
  const box = (await form(page).boundingBox())!;
  expect(text.y + text.height).toBeLessThanOrEqual(send.y + 2);
  expect(text.width).toBeGreaterThanOrEqual(0.8 * box.width);
  expect(box.x + box.width - (send.x + send.width)).toBeLessThanOrEqual(12);
}

/**
 * How far the text line in the box sits from Send's centre, in px. The LINE, not the box: the box
 * is centred in its row at rest, so a box height kept from another layout shows only as the line
 * sitting low inside it (LUM-1047 fix pass 2).
 */
async function lineOffFromSend(page: Page): Promise<number> {
  const line = await form(page)
    .getByRole("textbox")
    .evaluate((el) => {
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return r.top + parseFloat(cs.borderTopWidth) + parseFloat(cs.paddingTop) + parseFloat(cs.lineHeight) / 2;
    });
  const send = (await form(page).getByRole("button", { name: "Send", exact: true }).boundingBox())!;
  return Math.abs(line - (send.y + send.height / 2));
}

/** Distance of the transcript's scroll position from its end. */
const transcript = (page: Page) => page.getByRole("region", { name: /conversation transcript/i });
const fromBottom = (page: Page) => transcript(page).evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight);

function longChat(): ReturnType<typeof msg>[] {
  return Array.from({ length: 40 }, (_, i) =>
    msg(i + 1, i % 2 === 0 ? "user" : "assistant", `Message number ${i + 1} with a little text to fill the line.`),
  );
}

async function openLong(page: Page): Promise<void> {
  await setup(page, { messages: longChat() });
  await openSaved(page);
  await expect.poll(() => fromBottom(page)).toBeLessThanOrEqual(2);
}

/** Wait until the form's own transitions (`transition-shadow`) have finished. */
async function settled(page: Page): Promise<void> {
  await expect.poll(() => form(page).evaluate((el) => el.getAnimations().length)).toBe(0);
}

// LUM-1041: follow-up suggestions are on by default; answer them empty so a mocked answer never
// asks the live stack behind this page for a real generation. No assertion depends on them.
test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/chat/followups", (r) =>
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ suggestions: [], skipped: null }) }),
  );
});

/** A saved chat with both lines that step aside while typing: the weekly line and the privacy hint. */
async function setupWithQuietLines(page: Page): Promise<Stub> {
  const ok = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  const stub = await setup(page, {
    models: [...MODELS, { id: "mock-online", label: "Mock Online", enabled: false, is_local: false, disabled_reason: "privacy_mode" }],
  });
  await page.route("**/api/v1/me/privacy-mode", (r) =>
    r.fulfill(
      ok({
        instance: { privacy_mode: "local_only", privacy_effective: "local_only" },
        user_restriction: "inherit",
        privacy_effective: "local_only",
        choices: ["local_only"],
        health_online: false,
      }),
    ),
  );
  await page.route("**/api/v1/me/online-activity?*", (r) =>
    r.fulfill(
      ok({
        week: 1,
        week_start: "2026-12-06T23:00:00Z",
        week_end: "2026-12-13T23:00:00Z",
        timezone: "Europe/Berlin",
        timezone_source: "saved",
        online_questions: 2,
        local_questions: 3,
        by_model: [{ model: "mock-online", questions: 2 }],
        kinds: [],
        chats: [],
        more_chats: 0,
        other_online: 0,
        recorded_since: null,
        lookup_models: [],
        connected_app_last_used_at: null,
        background_online: [],
        checks_failed: [],
      }),
    ),
  );
  await openSaved(page);
  await expect(page.getByTestId("weekly-online-line")).toBeVisible();
  await expect(page.getByTestId("privacy-blocked-hint")).toBeVisible();
  return stub;
}

// The wrappers are measured, not their children: a hidden child keeps its own size.
const quietLines = (page: Page) => page.locator(".lumogis-steps-aside");
const heights = (page: Page) => quietLines(page).evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height));
const textBox = (page: Page) => form(page).getByRole("textbox");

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

  test("while typing, the weekly line and the privacy hint take no room", async ({ page }) => {
    await setupWithQuietLines(page);
    const rest = await heights(page);
    expect(rest).toHaveLength(2);
    for (const h of rest) expect(h).toBeGreaterThan(0);
    const before = (await transcript(page).boundingBox())!.height;

    await textBox(page).click();
    await expect.poll(() => heights(page)).toEqual([0, 0]);
    await stable(page);
    expect((await transcript(page).boundingBox())!.height - before).toBeGreaterThanOrEqual(rest[0]! + rest[1]!);
    // Nor do their gaps: the column around the box is as high as the box.
    const column = (await quietLines(page).first().locator("..").boundingBox())!;
    expect(Math.abs(column.height - (await form(page).boundingBox())!.height)).toBeLessThanOrEqual(1);

    await page.setViewportSize({ width: 390, height: 420 });
    await expect.poll(async () => (await transcript(page).boundingBox())!.height).toBeGreaterThanOrEqual(150);
    await expect(page.getByLabel("assistant message").last()).toBeInViewport();

    await page.setViewportSize({ width: 390, height: 844 });
    await textBox(page).blur();
    await page.waitForTimeout(REST_DELAY_MS + 50);
    await expect.poll(() => heights(page)).toEqual(rest);
  });

  // A button that takes the focus: the tab bar and the lines must not move under the finger.
  test("they come back only after the delay when a tap takes the focus from the box", async ({ page }) => {
    const stub = await setupWithQuietLines(page);
    const rest = await heights(page);
    const good = page.getByLabel("assistant message").last().getByRole("button", { name: "Good answer", exact: true });
    await textBox(page).tap();
    await expect.poll(() => heights(page)).toEqual([0, 0]);
    await stable(page);
    // Timed in the page, so that the test runner's own delays don't count.
    await textBox(page).evaluate((box) => {
      box.addEventListener(
        "blur",
        () => {
          const left = performance.now();
          window.setTimeout(() => {
            const lines = [...document.querySelectorAll(".lumogis-steps-aside")];
            Object.assign(window, {
              soon: { after: performance.now() - left, heights: lines.map((el) => el.getBoundingClientRect().height) },
            });
          }, 100);
        },
        { once: true },
      );
    });

    await good.tap();
    const soon = await (await page.waitForFunction(() => (window as { soon?: unknown }).soon)).jsonValue();
    expect((soon as { after: number }).after).toBeLessThan(300);
    expect((soon as { heights: number[] }).heights).toEqual([0, 0]);
    await expect(textBox(page)).not.toBeFocused();
    await expect(good).toHaveAttribute("aria-pressed", "true");
    expect(stub.ratingCalls).toHaveLength(1);
    await page.waitForTimeout(REST_DELAY_MS + 50);
    await expect.poll(() => heights(page)).toEqual(rest);
  });

  test("a tap on Send while they are hidden sends exactly one message", async ({ page }) => {
    await setupWithQuietLines(page);
    let sent = 0;
    page.on("request", (r) => {
      if (r.url().endsWith("/api/v1/chat/completions")) sent += 1;
    });
    await textBox(page).click();
    await textBox(page).fill("And the gutters?");
    await expect.poll(() => heights(page)).toEqual([0, 0]);
    await form(page).getByRole("button", { name: "Send", exact: true }).tap();
    await expect(page.getByText("A temporary answer.").first()).toBeVisible();
    await page.waitForTimeout(REST_DELAY_MS + 50);
    expect(sent).toBe(1);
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

  test("at rest the composer is one row: +, text, Dictate and Send; the model is not shown", async ({ page }) => {
    await setup(page, { voice: true });
    await openSaved(page);
    await expect(form(page)).toHaveAttribute("data-state", "rest");
    await expect(form(page).getByRole("button", { name: "Dictate" })).toBeVisible();
    await expectOneRow(page, { send: "Send" });
    const chip = (await page.getByTestId("composer-model").boundingBox())!;
    expect(chip.width).toBeLessThanOrEqual(1);
    expect(chip.height).toBeLessThanOrEqual(1);
  });

  test("tapping into the box opens two rows with the full model name", async ({ page }) => {
    await setup(page, { voice: true });
    await openSaved(page);
    await form(page).getByRole("textbox").tap();
    await expectOpen(page);
    const text = (await form(page).getByRole("textbox").boundingBox())!;
    const chip = (await form(page).getByRole("combobox", { name: "Model" }).boundingBox())!;
    expect(chip.y).toBeGreaterThanOrEqual(text.y + text.height - 2);
    // LUM-1047 fix pass 2: the name and a house icon, no "Local ·" prefix.
    const label = chipName(page);
    await expect(label).toBeVisible();
    await expect(label).toHaveText("Mock A");
    await expect(page.getByTestId("composer-model").locator("svg").first()).toBeVisible();
    const fits = await label.evaluate((el) => el.scrollWidth <= el.clientWidth);
    expect(fits).toBe(true);
  });

  test("tapping the model keeps the box open", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    await form(page).getByRole("textbox").tap();
    await expect(form(page)).toHaveAttribute("data-state", "open");
    // Playwright cannot drive the native picker; focus is what the picker's tap does.
    await form(page).getByRole("combobox", { name: "Model" }).focus();
    await page.waitForTimeout(500); // past the 350 ms close delay
    await expect(form(page)).toHaveAttribute("data-state", "open");
  });

  test("a model error shows at rest", async ({ page }) => {
    await setup(page);
    await page.route("**/api/v1/models", (r) =>
      r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "boom" }) }),
    );
    await openSaved(page);
    await expect(form(page).getByRole("alert")).toBeVisible({ timeout: 15_000 });
    await expect(form(page).getByRole("textbox")).not.toBeFocused();
    await expect(form(page)).toHaveAttribute("data-state", "open");
    await expect(form(page).getByRole("button", { name: "Retry" })).toBeVisible();
  });

  test("the composer is one row without voice", async ({ page }) => {
    await setup(page, { voice: false });
    await openSaved(page);
    await expect(form(page).getByRole("button", { name: "Dictate" })).toHaveCount(0);
    await expect(form(page)).toHaveAttribute("data-state", "rest");
    await expectOneRow(page, { send: "Send", minText: 140 });
  });

  test("the composer is one row in a temporary chat", async ({ page }) => {
    await setup(page);
    await loginWithSmokeCredentials(page);
    await page.goto("/chat/temporary");
    await expect(page.getByTestId("temporary-chat-banner")).toBeVisible({ timeout: 30_000 });
    await expect(form(page)).toHaveAttribute("data-state", "rest");
    await expectOneRow(page, { send: "Send" });
  });

  test("Stop sits where Send was while an answer streams", async ({ page }) => {
    await setup(page, { held: true });
    await openSaved(page);
    // Fill first: the box opens, and Send is measured in the layout Stop will appear in.
    await form(page).getByRole("textbox").fill("A question");
    await expect(form(page)).toHaveAttribute("data-state", "open");
    const sendBefore = (await form(page).getByRole("button", { name: "Send", exact: true }).boundingBox())!;
    const textBefore = (await form(page).getByRole("textbox").boundingBox())!;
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
    await form(page).getByRole("textbox").tap();
    await expect(chipName(page)).toBeVisible();
    await expect(chipName(page)).toHaveText("Mock A");
    await expect(page.getByTestId("composer-model").locator("svg").first()).toBeVisible();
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

  test("the latest message stays in view when the keyboard opens", async ({ page }) => {
    // A viewport resize stands in for the iOS keyboard (844 - 336 px); Chromium is not iOS.
    await openLong(page);
    const before = await transcript(page).evaluate((el) => el.clientHeight);
    await form(page).getByRole("textbox").tap();
    await page.setViewportSize({ width: 390, height: 508 });
    // The shrink reached the transcript, not only the composer opening.
    await expect.poll(() => transcript(page).evaluate((el) => el.clientHeight)).toBeLessThanOrEqual(before - 300);
    await expect.poll(() => fromBottom(page), { timeout: 2_000 }).toBeLessThanOrEqual(2);
    const region = (await transcript(page).boundingBox())!;
    const last = (await page.getByRole("article").last().boundingBox())!;
    expect(last.y + last.height).toBeLessThanOrEqual(region.y + region.height + 1);
  });

  test("Jump to latest is a round icon button", async ({ page }) => {
    await openLong(page);
    // The hook detaches on a wheel up; set the position by hand (touch emulation has no wheel).
    await transcript(page).evaluate((el) => {
      el.dispatchEvent(new WheelEvent("wheel", { deltaY: -100 }));
      el.scrollTop = 0;
    });
    const jump = page.getByRole("button", { name: "Jump to latest" });
    await expect(jump).toBeVisible();
    await expect(jump).toHaveText("");
    const box = (await jump.boundingBox())!;
    expect(Math.abs(box.width - box.height)).toBeLessThanOrEqual(1);
    expect(box.width).toBeGreaterThanOrEqual(43.5);
    await jump.click();
    await expect(jump).toBeHidden();
    await expect.poll(() => fromBottom(page)).toBeLessThanOrEqual(2);
  });

  test("no glow around the focused box on a touch screen", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const style = () => form(page).evaluate((el) => ({ shadow: getComputedStyle(el).boxShadow, border: getComputedStyle(el).borderColor }));
    const before = await style();
    await form(page).getByRole("textbox").tap();
    await expect(form(page)).toHaveAttribute("data-state", "open");
    await settled(page);
    const after = await style();
    expect(after.border).not.toBe(before.border); // the focus happened
    expect(after.shadow).toBe(before.shadow);
  });

  // LUM-1047 fix pass 2, G3: off models leave the picker (Settings → AI models explains them).
  test("the picker has no disabled options", async ({ page }) => {
    await setup(page, {
      models: [...MODELS, { id: "mock-off", label: "Mock Off", enabled: false, is_local: false, disabled_reason: "no_credentials" }],
    });
    await openSaved(page);
    const select = form(page).getByRole("combobox", { name: "Model" });
    await expect(select).toBeAttached();
    await expect(select.locator("option")).toHaveCount(MODELS.length);
    await expect(select.locator("option[disabled]")).toHaveCount(0);
  });

  // LUM-1047 fix pass 2, G4: "Ask Lumogis", upright, accessible name unchanged.
  test("the box says Ask Lumogis in upright text", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const box = page.getByRole("textbox", { name: "Message", exact: true });
    await expect(box).toHaveAttribute("placeholder", "Ask Lumogis");
    expect(await box.evaluate((el) => getComputedStyle(el, "::placeholder").fontStyle)).toBe("normal");
    expect(await box.evaluate((el) => getComputedStyle(el).fontStyle)).toBe("normal");
  });

  // LUM-1047 fix pass 2, G4: after a send the box rests again with its text centred on Send.
  test("after a send and a blur the resting text is centred on Send", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const box = form(page).getByRole("textbox");
    await box.tap();
    await box.fill("A question");
    await form(page).getByRole("button", { name: "Send", exact: true }).click();
    await expect(page.getByLabel("assistant message").last()).toContainText("A temporary answer.", { timeout: 15_000 });
    await box.blur();
    await page.waitForTimeout(REST_DELAY_MS + 150);
    await expect(form(page)).toHaveAttribute("data-state", "rest");
    await stable(page);
    expect(await lineOffFromSend(page)).toBeLessThanOrEqual(1);
  });

  test("an empty chat has the box at the bottom and the first send does not move it", async ({ page }) => {
    await setup(page);
    await loginWithSmokeCredentials(page);
    await page.goto("/chat");
    await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
    if (!(await page.getByTestId("chat-home").isVisible().catch(() => false))) {
      await page.getByRole("button", { name: /^(New chat|Start a new chat)$/ }).first().click();
    }
    const home = page.getByTestId("chat-home");
    await expect(home).toBeVisible();
    const box = form(page).getByRole("textbox");
    await box.tap();
    await box.fill("Hello");
    await expect(form(page)).toHaveAttribute("data-state", "open");
    const heading = (await home.getByRole("heading", { level: 1 }).boundingBox())!;
    const before = (await form(page).boundingBox())!;
    expect(heading.y).toBeLessThan(before.y);
    await form(page).getByRole("button", { name: "Send", exact: true }).click();
    await expect(page.getByLabel("assistant message").first()).toBeVisible({ timeout: 15_000 });
    await expect(home).toHaveCount(0);
    const after = (await form(page).boundingBox())!;
    expect(Math.abs(after.y - before.y)).toBeLessThanOrEqual(8);
    // One mount: the text box kept its focus, so a phone keyboard would stay up.
    await expect(box).toBeFocused();
  });
});

test.describe("LUM-1047 chat on a desktop (1440)", () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("with a mouse and keyboard nothing steps aside while typing", async ({ page }) => {
    await setupWithQuietLines(page);
    const rest = await heights(page);
    await textBox(page).click();
    await expect.poll(() => heights(page)).toEqual(rest);
    await expect(page.getByTestId("weekly-online-line")).toBeVisible();
    await expect(page.getByTestId("privacy-blocked-hint")).toBeVisible();
  });

  test("the composer is two rows and the keyboard hints show", async ({ page }) => {
    await setup(page, { voice: true });
    await openSaved(page);
    const text = (await form(page).getByRole("textbox").boundingBox())!;
    const send = (await form(page).getByRole("button", { name: "Send", exact: true }).boundingBox())!;
    expect(text.y).toBeLessThan(send.y);
    await expect(page.getByText(/Esc stops an answer/)).toBeVisible();
    // At 560 px and up the chip shows without focus (the rest state is phone-only).
    await form(page).getByRole("textbox").blur();
    await page.waitForTimeout(500);
    await expect(chipName(page)).toBeVisible();
    await expect(chipName(page)).toHaveText("Mock A");
    await expect(page.getByTestId("composer-model").locator("svg").first()).toBeVisible();
  });

  test("the glow stays with a mouse and keyboard", async ({ page }) => {
    await setup(page);
    await openSaved(page);
    const box = form(page).getByRole("textbox");
    await box.blur();
    await page.waitForTimeout(500);
    await settled(page);
    const before = await form(page).evaluate((el) => getComputedStyle(el).boxShadow);
    await box.focus();
    await settled(page);
    const after = await form(page).evaluate((el) => getComputedStyle(el).boxShadow);
    expect(after).not.toBe(before);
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

// LUM-1047 fix pass 2, G4: a width crossing 560 px (a phone turned sideways and back) changes the
// padding through a container query without a state change; the box is measured again. Its own
// describe without `isMobile` (viewport resizes under mobile emulation also rescale the page);
// `hasTouch` keeps `pointer: coarse`, so the 44 px buttons are the ones a phone has.
test.describe("LUM-1047 composer across the 560 px line (touch)", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("the resting text stays centred on Send after 700 → 390 and 390 → 700 → 390", async ({ page }) => {
    await setup(page);
    // Loaded wide first: the first measurement is the wide box's.
    await page.setViewportSize({ width: 700, height: 844 });
    await openSaved(page);
    const expectCentred = async () => {
      await expect(form(page)).toHaveAttribute("data-state", "rest");
      await stable(page);
      await expect.poll(() => lineOffFromSend(page)).toBeLessThanOrEqual(1);
    };
    await page.setViewportSize({ width: 390, height: 844 });
    await expectCentred();
    await page.setViewportSize({ width: 700, height: 844 });
    await stable(page);
    await page.setViewportSize({ width: 390, height: 844 });
    await expectCentred();
  });
});

test.describe("LUM-1047 chat at 320 px", () => {
  test.use({ viewport: { width: 320, height: 640 }, hasTouch: true, isMobile: true });
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("at rest one row, open two rows; Send on screen in both", async ({ page }) => {
    await setup(page, { voice: true });
    await openSaved(page);
    await expect(form(page)).toHaveAttribute("data-state", "rest");
    await expectOneRow(page, { send: "Send" });
    // No room for Talk in the one row (LUM-1042); it is there once the box is open, and at rest
    // from the first width where everything fits.
    const talk = page.getByTestId("composer-talk");
    await expect(talk).toBeHidden();
    for (const [width, shown] of [[354, false], [355, true], [360, true]] as const) {
      await page.setViewportSize({ width, height: 640 });
      await expect(talk).toBeVisible({ visible: shown });
      await expectOneRow(page, { send: "Send" });
    }
    await page.setViewportSize({ width: 320, height: 640 });
    await form(page).getByRole("textbox").tap();
    await expectOpen(page);
    await expect(talk).toBeVisible();
    const send = (await form(page).getByRole("button", { name: "Send", exact: true }).boundingBox())!;
    expect(send.x).toBeGreaterThanOrEqual(0);
    expect(send.x + send.width).toBeLessThanOrEqual(320);
  });
});
