// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — voice mode ("Talk") in a real browser: the loop's wiring to the microphone, the
// speech routes and the chat. Chromium's fake microphone plays one committed clip (Kokoro
// saying "What's in the freezer list?", 1 s of silence before it, 3 s after). `%noloop`: the
// default loops the file, which would make a second utterance.
//
// What this does NOT prove: that the browser's echo cancellation removes Lumogis's own voice
// from the microphone (Chromium's fake device has no echo) — that is Chunk P on real devices.
// Core's answers and the speech engines are MOCKED with `page.route`: what the engines say is
// proved in pytest; this spec asserts what the BROWSER sends and shows. The WebRTC processing
// is switched OFF on the real call (the app's constraints are recorded first), so noise
// suppression cannot remove the clip: the test checks the loop's wiring, not WebRTC.
//
// Web search shown in the sheet (and its switch) is covered in Vitest (VoiceModeSheet.test.tsx):
// the line and the switch are client logic, and the + menu path to it is already proved by
// chat-web-search.spec.ts, so a second e2e path here would only repeat that.
//
// Not in JOURNEY_SPECS: it runs in the full suite (nightly, PRs into main). Needs a signed-in
// stack like the other chat specs (skipped without smoke credentials).

import { fileURLToPath } from "node:url";

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const CLIP = fileURLToPath(new URL("./fixtures/voice-question.wav", import.meta.url));
const MODELS = [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true }];

test.use({
  permissions: ["microphone"],
  launchOptions: {
    args: [
      "--use-fake-ui-for-media-stream",
      "--use-fake-device-for-media-stream",
      `--use-file-for-fake-audio-capture=${CLIP}%noloop`,
    ],
  },
});

// A short silent WAV: what the mocked /speak returns.
function silentWav(): Buffer {
  const rate = 16000;
  const data = Buffer.alloc(rate * 0.2 * 2);
  const h = Buffer.alloc(44);
  h.write("RIFF", 0);
  h.writeUInt32LE(36 + data.length, 4);
  h.write("WAVEfmt ", 8);
  h.writeUInt32LE(16, 16);
  h.writeUInt16LE(1, 20);
  h.writeUInt16LE(1, 22);
  h.writeUInt32LE(rate, 24);
  h.writeUInt32LE(rate * 2, 28);
  h.writeUInt16LE(2, 32);
  h.writeUInt16LE(16, 34);
  h.write("data", 36);
  h.writeUInt32LE(data.length, 40);
  return Buffer.concat([h, data]);
}

interface Seen {
  transcribes: number;
  speaks: string[];
  chatBodies: Array<Record<string, unknown>>;
  hosts: Set<string>;
  chatAborted: number;
}

async function mock(
  page: Page,
  o: { home: boolean; webSearch?: boolean; slowChat?: boolean; voiceAvailable?: boolean },
): Promise<Seen> {
  const seen: Seen = { transcribes: 0, speaks: [], chatBodies: [], hosts: new Set(), chatAborted: 0 };
  const origin = new URL(page.url() === "about:blank" ? "http://127.0.0.1" : page.url()).host;
  void origin;
  page.on("request", (r) => seen.hosts.add(new URL(r.url()).host));
  page.on("requestfailed", (r) => {
    if (r.url().endsWith("/api/v1/chat/completions")) seen.chatAborted += 1;
  });
  const ok = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  // The constraints the app asks for are recorded, then the real call runs with WebRTC's
  // processing off (it would remove the clip).
  await page.addInitScript(() => {
    const md = navigator.mediaDevices;
    const real = md.getUserMedia.bind(md);
    (window as unknown as { __constraints: unknown }).__constraints = null;
    md.getUserMedia = (c?: MediaStreamConstraints) => {
      (window as unknown as { __constraints: unknown }).__constraints = c;
      return real({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } });
    };
  });
  await page.route("**/api/v1/models", (r) => r.fulfill(ok({ models: MODELS })));
  await page.route("**/api/v1/me/shell", async (route) => {
    const res = await route.fetch().catch(() => null);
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
        ...real,
        web_search_available: o.webSearch === true,
        voice_available: o.voiceAvailable !== false,
        home_voice_available: o.home,
      }),
    );
  });
  // Opening Talk wakes the speech engine (silence, then "Hello."); neither is counted.
  let woken = false;
  await page.route("**/api/v1/voice/transcribe", (r) => {
    if (woken) seen.transcribes += 1;
    woken = true;
    return r.fulfill(ok({ text: "What's in the freezer list?", language: "en", duration_seconds: 2, provider: "fake", model: "m", segments: [] }));
  });
  await page.route("**/api/v1/voice/speak", (r) => {
    const text = String(r.request().postDataJSON()?.text ?? "");
    if (text !== "Hello.") seen.speaks.push(text);
    return r.fulfill({ status: 200, contentType: "audio/wav", body: silentWav() });
  });
  await page.route("**/api/v1/chat/completions", (r) => {
    seen.chatBodies.push(r.request().postDataJSON() as Record<string, unknown>);
    if (o.slowChat) return; // never answers: the request stays open until the page aborts it
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "mock-a" };
    const events = [
      { ...base, choices: [{ index: 0, delta: { content: "The freezer list has peas and bread. " }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: { content: "Anything else?" }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
    ];
    return r.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join(""),
    });
  });
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (r) =>
    r.fulfill(ok({ conversations: [], next_cursor: null, pinned: [] })),
  );
  return seen;
}

async function openChat(page: Page): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto("/chat");
  await expect(page.getByLabel(/^message$/i)).toBeVisible({ timeout: 30_000 });
}

test.describe("voice mode (LUM-1042)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("V1 loop: listen, transcribe, answer as a voice turn, speak two sentences, listen again", async ({ page }) => {
    const seen = await mock(page, { home: true });
    await openChat(page);
    await page.getByRole("button", { name: "Talk with Lumogis" }).click();
    await expect(page.getByTestId("voice-status")).toContainText("Listening");
    await expect.poll(() => seen.transcribes, { timeout: 20_000 }).toBe(1);
    await expect.poll(() => seen.chatBodies.length, { timeout: 20_000 }).toBe(1);
    expect(seen.chatBodies[0]).toMatchObject({ voice: true });
    await expect.poll(() => seen.speaks.length, { timeout: 20_000 }).toBeGreaterThanOrEqual(2);
    expect(seen.speaks[0]).toContain("peas and bread");
    await expect(page.getByTestId("voice-status")).toContainText("Listening", { timeout: 20_000 });
    const c = (await page.evaluate(() => (window as unknown as { __constraints: unknown }).__constraints)) as {
      audio: Record<string, boolean>;
    };
    expect(c.audio).toMatchObject({ echoCancellation: true, noiseSuppression: true, autoGainControl: true });
    // the question and answer are in the chat behind the sheet
    await page.getByTestId("voice-end").click();
    await expect(page.getByText("What's in the freezer list?").first()).toBeVisible();
  });

  test("V2 tap interrupt: the chat request is aborted and the sheet listens again", async ({ page }) => {
    const seen = await mock(page, { home: true, slowChat: true });
    await openChat(page);
    await page.getByRole("button", { name: "Talk with Lumogis" }).click();
    await expect.poll(() => seen.chatBodies.length, { timeout: 20_000 }).toBe(1);
    await expect(page.getByTestId("voice-status")).toContainText("Thinking");
    await page.getByRole("button", { name: "Interrupt" }).click();
    await expect.poll(() => seen.chatAborted).toBeGreaterThanOrEqual(1);
    await expect(page.getByTestId("voice-status")).toContainText("Listening");
  });

  test("V3 local only: the answer is spoken with the on-device voice and nothing leaves the origin", async ({ page }) => {
    await page.addInitScript(() => {
      const voices = [
        { name: "Cloud", lang: "en-US", localService: false, default: true, voiceURI: "cloud" },
        { name: "Local", lang: "en-US", localService: true, default: false, voiceURI: "local" },
      ];
      const spoken: Array<{ local: boolean | null }> = [];
      (window as unknown as { __spoken: typeof spoken }).__spoken = spoken;
      Object.defineProperty(window, "speechSynthesis", {
        configurable: true,
        value: {
          getVoices: () => voices,
          addEventListener: () => undefined,
          removeEventListener: () => undefined,
          cancel: () => undefined,
          speak: (u: { voice: { localService: boolean } | null; onstart?: () => void; onend?: () => void }) => {
            spoken.push({ local: u.voice?.localService ?? null });
            setTimeout(() => u.onstart?.(), 0);
            setTimeout(() => u.onend?.(), 20);
          },
        },
      });
      (window as unknown as { SpeechSynthesisUtterance: unknown }).SpeechSynthesisUtterance = class {
        voice: unknown = null;
        lang = "";
        onstart: (() => void) | null = null;
        onend: (() => void) | null = null;
        onerror: (() => void) | null = null;
        constructor(public text: string) {}
      };
    });
    const seen = await mock(page, { home: false });
    await openChat(page);
    const appHost = new URL(page.url()).host;
    await page.getByRole("button", { name: "Talk with Lumogis" }).click();
    await expect.poll(() => seen.chatBodies.length, { timeout: 20_000 }).toBe(1);
    await expect
      .poll(() => page.evaluate(() => (window as unknown as { __spoken: unknown[] }).__spoken.length), { timeout: 20_000 })
      .toBeGreaterThan(0);
    const spoken = await page.evaluate(() => (window as unknown as { __spoken: Array<{ local: boolean | null }> }).__spoken);
    expect(spoken.every((s) => s.local === true)).toBe(true);
    expect(seen.speaks).toHaveLength(0);
    expect([...seen.hosts].filter((h) => h !== appHost)).toEqual([]);
  });

  test("V4 no voice at all: the answer is shown, not spoken", async ({ page }) => {
    await page.addInitScript(() => {
      Object.defineProperty(window, "speechSynthesis", {
        configurable: true,
        value: { getVoices: () => [], addEventListener: () => undefined, removeEventListener: () => undefined, cancel: () => undefined, speak: () => undefined },
      });
    });
    const seen = await mock(page, { home: false });
    await openChat(page);
    await page.getByRole("button", { name: "Talk with Lumogis" }).click();
    await expect(page.getByTestId("voice-text-only")).toContainText("Answers are shown, not spoken, on this device.");
    await expect.poll(() => seen.chatBodies.length, { timeout: 20_000 }).toBe(1);
    expect(seen.speaks).toHaveLength(0);
  });

  test("V5 End while the answer streams: the sheet closes and the answer is not stopped", async ({ page }) => {
    const seen = await mock(page, { home: true, slowChat: true });
    await openChat(page);
    await page.getByRole("button", { name: "Talk with Lumogis" }).click();
    await expect.poll(() => seen.chatBodies.length, { timeout: 20_000 }).toBe(1);
    await page.getByTestId("voice-end").click();
    await expect(page.getByTestId("voice-sheet")).toBeHidden();
    expect(seen.chatAborted).toBe(0); // End stops audio, not the answer
  });

  test("V6 hidden: no Talk without speech-to-text", async ({ page }) => {
    await mock(page, { home: true, voiceAvailable: false });
    await openChat(page);
    await expect(page.getByRole("button", { name: "Talk with Lumogis" })).toHaveCount(0);
  });
});
