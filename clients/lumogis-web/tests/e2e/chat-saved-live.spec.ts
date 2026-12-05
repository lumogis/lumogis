// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-994 — live-model proof that chats are saved on the server as you go: a chat sent
// with a real model is listed and shown on a fresh page, a Stop keeps the partial answer
// across a reload, and a tab holding an old copy of the chat is refused with a message
// instead of interleaving.
//
// LUM-1017 adds one step: a small .txt is attached with the paperclip and sent. This is the only
// test where the browser's XHR + FormData + Bearer upload meets the real Core; the chip's link
// to the Library copy is proved on the reloaded chat, not on a mock.
//
// WHAT THIS SPEC DOES NOT PROVE (pytest does, in Core): the order of messages, the order
// and paging of the chat list, when the summary is made (30 quiet minutes, or on a new
// chat), and entity counts. A browser run cannot see or time those without re-computing
// them, so they are not asserted here.
//
// Needs a model, so it cannot run on the slim CI stack (ADR-064: no Ollama). Same gate as
// capture-inbox-archive-live.spec.ts and admin_ollama_mutations.spec.ts: the Ollama lane
// sets LUMOGIS_E2E_EXPECT_OLLAMA=1. It is not in CI today (the lane is label-gated, LUM-791);
// it is a required by-hand step at /verify-plan against a stack with Ollama, output recorded.
//
//   export LUMOGIS_WEB_SMOKE_EMAIL=...
//   export LUMOGIS_WEB_SMOKE_PASSWORD='...'   # >= 12 chars
//   export LUMOGIS_E2E_EXPECT_OLLAMA=1
//
// "Another tab" is a second page of the same browser context: a second login as the smoke
// user would revoke the first tab's refresh token (single active jti, see session-harness.ts).

import { test, expect, type Page } from "@playwright/test";

import { dismissOnboardingIfPresent, hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const expectOllama =
  process.env.LUMOGIS_E2E_EXPECT_OLLAMA === "1"
    ? ""
    : "Set LUMOGIS_E2E_EXPECT_OLLAMA=1 (these tests send real messages; the slim stack has no Ollama).";

const ANSWER_TIMEOUT_MS = 120_000;

function transcript(page: Page) {
  return page.getByRole("region", { name: /conversation transcript/i });
}

async function send(page: Page, text: string): Promise<void> {
  await page.getByLabel("Message", { exact: true }).fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

/** The answer has finished streaming: the Stop button is gone and a non-empty answer is on screen. */
async function waitForAnswer(page: Page): Promise<void> {
  await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0, { timeout: ANSWER_TIMEOUT_MS });
  await expect(transcript(page).getByLabel("assistant message").last()).not.toHaveText(/^\s*$/);
}

function chatIdFromUrl(page: Page): string {
  const m = /\/chat\/([0-9a-f-]{36})$/.exec(new URL(page.url()).pathname);
  expect(m, `expected /chat/<id>, got ${page.url()}`).not.toBeNull();
  return m![1]!;
}

// LUM-1041: follow-up suggestions are off here, so live timings stay comparable. Their cost on a
// real model is measured on purpose (LUM-1041 Pass 0; LUM-1027 decides for its own perf run).
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("lumogis-followups-hidden", "1"));
});

test.describe("LUM-994 chats saved on the server (live model)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!!expectOllama, expectOllama);
  test.describe.configure({ mode: "serial", timeout: 300_000 });

  test("a sent chat is listed straight away and a fresh page shows its transcript", async ({ page, context }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/chat");
    const question = `Reply with one short sentence about pineapples. ${Date.now()}`;

    await send(page, question);
    // The first chunk gives the chat its address.
    await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}$/, { timeout: ANSWER_TIMEOUT_MS });
    const chatId = chatIdFromUrl(page);
    await waitForAnswer(page);

    // Listed from the first message (no summary needed).
    await expect(page.getByTestId("conversation-sidebar").locator(`[data-conversation-id="${chatId}"]`)).toBeVisible();

    // Close the page; a new one opens the same chat from the server.
    await page.close();
    const fresh = await context.newPage();
    await fresh.goto(`/chat/${chatId}`);
    await dismissOnboardingIfPresent(fresh);
    await expect(transcript(fresh).getByText(question)).toBeVisible({ timeout: 30_000 });
    await expect(transcript(fresh).getByLabel("assistant message").first()).not.toHaveText(/^\s*$/);
    await expect(fresh.getByTestId("conversation-sidebar").locator(`[data-conversation-id="${chatId}"]`)).toBeVisible();
  });

  test("Stop keeps the partial answer: after a reload it shows with 'Stopped'", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/chat");

    await send(page, `Write a very long story about a lighthouse keeper, at least 800 words. ${Date.now()}`);
    await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}$/, { timeout: ANSWER_TIMEOUT_MS });
    const chatId = chatIdFromUrl(page);
    const answer = transcript(page).getByLabel("assistant message").last();
    // Some text has streamed, then Stop.
    await expect(answer).toContainText(/\S{3,}/, { timeout: ANSWER_TIMEOUT_MS });
    await page.getByRole("button", { name: "Stop" }).click();
    await expect(answer.getByText("Stopped")).toBeVisible();
    // The question is saved, so the composer is not refilled.
    await expect(page.getByLabel("Message", { exact: true })).toHaveValue("");

    await page.reload();
    await dismissOnboardingIfPresent(page);
    await expect(page).toHaveURL(new RegExp(`/chat/${chatId}$`));
    // Core's finaliser saves the partial text a moment after the disconnect.
    const saved = transcript(page).getByLabel("assistant message").last();
    await expect(saved.getByText("Stopped")).toBeVisible({ timeout: 30_000 });
    await expect(saved).toContainText(/\S{3,}/);
  });

  test("a tab holding an old copy of the chat is told it changed on another device", async ({ page, context }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/chat");
    await send(page, `Reply with the word one. ${Date.now()}`);
    await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}$/, { timeout: ANSWER_TIMEOUT_MS });
    const chatId = chatIdFromUrl(page);
    await waitForAnswer(page);

    // A second tab opens the chat and now holds this copy of it.
    const other = await context.newPage();
    await other.goto(`/chat/${chatId}`);
    await dismissOnboardingIfPresent(other);
    await expect(transcript(other).getByLabel("assistant message").first()).not.toHaveText(/^\s*$/, { timeout: 30_000 });

    // The first tab sends another turn, so the second tab's copy is now old.
    await send(page, `Reply with the word two. ${Date.now()}`);
    await waitForAnswer(page);
    await expect(transcript(page).getByLabel("assistant message")).toHaveCount(2, { timeout: ANSWER_TIMEOUT_MS });

    // Sending from the old copy is refused, the text stays, and nothing is interleaved.
    const stale = `Sent from the old copy ${Date.now()}`;
    await other.bringToFront();
    await send(other, stale);
    await expect(other.getByRole("alert").filter({ hasText: "This chat changed on another device. Check the new messages, then send again." })).toBeVisible({
      timeout: 30_000,
    });
    await expect(other.getByLabel("Message", { exact: true })).toHaveValue(stale);
    // The refetch brings in the second turn the other tab sent.
    await expect(transcript(other).getByLabel("assistant message")).toHaveCount(2, { timeout: 30_000 });
    await other.close();
  });

  test("a file attached with the paperclip is read, sent, and shown on the question after a reload (LUM-1017)", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/chat");
    const marker = `pineapple-${Date.now()}`;

    // The real upload: XHR + FormData + Bearer against Core, then Core reads the file.
    await page.getByTestId("chat-attach-input").setInputFiles({
      name: "attached-note.txt",
      mimeType: "text/plain",
      buffer: Buffer.from(`A short note about ${marker}.\n`),
    });
    const chip = page.getByTestId("attachment-chip").first();
    await expect(chip).toContainText("attached-note.txt");
    await expect(chip).toContainText("Ready", { timeout: 60_000 });

    await send(page, `Reply with one short sentence about the attached note. ${Date.now()}`);
    await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}$/, { timeout: ANSWER_TIMEOUT_MS });
    const chatId = chatIdFromUrl(page);
    await waitForAnswer(page);

    // A fresh page: the saved question carries the file.
    await page.reload();
    await dismissOnboardingIfPresent(page);
    await expect(page).toHaveURL(new RegExp(`/chat/${chatId}$`));
    const question = transcript(page).getByLabel("user message").first();
    await expect(question.getByText("attached-note.txt")).toBeVisible({ timeout: 30_000 });
  });
});
