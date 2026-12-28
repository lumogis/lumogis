// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-977 step 2b — the notes page and quick editor against the real stack (L1–L8): write, edit,
// reopen, switch out of chat, add a photo and a recording, work offline, delete. No route mocks.
// None of them needs an embedder: on a stack where none has run, delete and switch-off still work (a
// missing recall collection counts as nothing to delete). What chat recalls is not asserted here (it
// is computed by the server and proven by orchestrator/tests/integration/test_capture_edit_recall_live.py).
// L10 (LUM-1102) proves only what is on screen at the default level, Local only: the quiet mark and the
// privacy sentence. The read itself (page text, the page check, recall, search) is computed by the
// server and proven by test_note_links_db.py and the unit tests; the e2e stack has no internet and
// member links refuse private addresses by design, so a readable page cannot be shown here.
//
// Chromium runs with a fake microphone (localhost is a secure context), so Voice records for real.
// Needs the smoke user. Run with E2E_REQUIRE_CREDS=1 so a missing credential fails instead of skipping.

import { expect, test, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

// A 1 x 1 PNG, built here so the spec needs no fixture file.
const PNG_1X1 = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==",
  "base64",
);

const tag = (): string => `e2e-notes-${Date.now()}-${Math.floor(Math.random() * 1e6)}`;
const photoInput = (page: Page) => page.getByTestId("note-photos-input");
const noteBody = (page: Page) => page.getByLabel("Note", { exact: true });
/** In-app Back: it flushes first, so wait for the grid before anything else (a reload sooner would hit the editor URL). */
async function back(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Back" }).click();
  await expect(page.getByTestId("capture-page")).toBeVisible({ timeout: 20_000 });
}
const status = (page: Page) => page.getByTestId("note-status");

// A fake microphone, for the whole file (a browser launch option cannot be set inside a describe).
test.use({ launchOptions: { args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] } });

test.describe("notes page and quick editor (live)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ permissions: ["microphone"], viewport: { width: 1280, height: 800 } });
  test.setTimeout(120_000);

  let created: string[] = [];

  test.beforeEach(async ({ page }) => {
    created = [];
    page.on("response", async (res) => {
      const req = res.request();
      if (req.method() === "POST" && new URL(res.url()).pathname === "/api/v1/captures" && res.status() === 201) {
        try {
          const j = (await res.json()) as { capture_id?: string };
          if (j.capture_id) created.push(j.capture_id);
        } catch {
          /* not json */
        }
      }
    });
    await page.addInitScript(() => {
      (window as unknown as { __csp: string[] }).__csp = [];
      document.addEventListener("securitypolicyviolation", (e) => {
        (window as unknown as { __csp: string[] }).__csp.push(`${e.violatedDirective} ${e.blockedURI}`);
      });
    });
    await loginWithSmokeCredentials(page);
  });

  test.afterEach(async ({ page, context }) => {
    // Leave no note behind: delete what this test created, through the page.
    await context.setOffline(false);
    for (const id of created) {
      try {
        await page.goto(`/capture/${id}`);
        const menu = page.getByRole("button", { name: "Note actions" });
        if (!(await menu.isVisible({ timeout: 10_000 }).catch(() => false))) continue;
        await menu.click();
        await page.getByRole("menuitem", { name: /Delete note/ }).click();
        await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
        await expect(page.getByTestId("capture-page")).toBeVisible({ timeout: 15_000 });
      } catch {
        /* best effort cleanup */
      }
    }
  });

  test("L1 write a note, add a second line after it is saved, and see both on the card without a reload", async ({ page }) => {
    const first = tag();
    const second = `${tag()}-second`;
    await page.goto("/capture");
    await page.getByRole("button", { name: "New note" }).click();
    await noteBody(page).fill(first);
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await noteBody(page).fill(`${first}\n${second}`);
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await back(page);
    const card = page.getByRole("button", { name: new RegExp(first) });
    await expect(card).toContainText(second);
    await page.reload();
    await expect(page.getByRole("button", { name: new RegExp(first) })).toContainText(second);
  });

  test("L2 edit a note, reopen it without a reload and edit again; both edits survive a reload", async ({ page }) => {
    const base = tag();
    await page.goto("/capture");
    await page.getByRole("button", { name: "New note" }).click();
    await noteBody(page).fill(base);
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await back(page);
    await page.getByRole("button", { name: new RegExp(base) }).click();
    await noteBody(page).fill(`${base}\nedit one`);
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await back(page);
    await page.getByRole("button", { name: new RegExp(base) }).click();
    await expect(noteBody(page)).toHaveValue(`${base}\nedit one`);
    await noteBody(page).fill(`${base}\nedit one\nedit two`);
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await back(page);
    await page.reload();
    await page.getByRole("button", { name: new RegExp(base) }).click();
    await expect(noteBody(page)).toHaveValue(`${base}\nedit one\nedit two`);
  });

  test("L3 Use in chat off shows Not in chat on the card after a reload; on again takes the mark away", async ({ page }) => {
    const text = tag();
    await page.goto("/capture");
    await page.getByRole("button", { name: "New note" }).click();
    await noteBody(page).fill(text);
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await page.getByRole("switch", { name: "Use in chat" }).click();
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await back(page);
    await page.reload();
    const card = page.getByRole("button", { name: new RegExp(text) });
    await expect(card.getByTestId("note-mark-not_in_chat")).toBeVisible();
    await card.click();
    await page.getByRole("switch", { name: "Use in chat" }).click();
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await back(page);
    // A stack without embeddings may show "Not in chat yet" instead: only "Not in chat" must be gone.
    await expect(page.getByRole("button", { name: new RegExp(text) }).getByTestId("note-mark-not_in_chat")).toHaveCount(0);
  });

  test("L4 a photo stays after it is saved and renders after a reload", async ({ page }) => {
    const text = tag();
    await page.goto("/capture");
    await page.getByRole("button", { name: "New note" }).click();
    await noteBody(page).fill(text);
    await photoInput(page).setInputFiles({ name: "dot.png", mimeType: "image/png", buffer: PNG_1X1 });
    await expect(status(page)).toHaveText("Saved", { timeout: 30_000 });
    await expect(page.getByAltText("Photo")).toBeVisible();
    await back(page);
    await page.reload();
    await page.getByRole("button", { name: new RegExp(text) }).click();
    const img = page.getByAltText("Photo");
    await expect(img).toBeVisible({ timeout: 20_000 });
    await expect.poll(() => img.evaluate((el: HTMLImageElement) => el.naturalWidth), { timeout: 15_000 }).toBeGreaterThan(0);
  });

  test("L5 a note written offline shows Not synced, uploads by itself when the connection returns, and stays after a reload", async ({
    page,
    context,
  }) => {
    const text = tag();
    await page.goto("/capture");
    await expect(page.getByTestId("capture-page")).toBeVisible();
    await context.setOffline(true);
    await page.waitForFunction(() => navigator.onLine === false);
    await page.getByRole("button", { name: "New note" }).click();
    await noteBody(page).fill(text);
    await expect(page).toHaveURL(/\/capture\/device\//);
    await back(page);
    const card = page.getByRole("button", { name: new RegExp(`${text}, not synced`) });
    await expect(card).toBeVisible();
    await context.setOffline(false);
    await page.waitForFunction(() => navigator.onLine === true);
    await expect(page.getByRole("button", { name: new RegExp(text) })).toBeVisible({ timeout: 45_000 });
    await expect(page.getByText("Not synced")).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole("button", { name: new RegExp(text) })).toBeVisible();
  });

  test("L6 delete removes the note for good", async ({ page }) => {
    const text = tag();
    await page.goto("/capture");
    await page.getByRole("button", { name: "New note" }).click();
    await noteBody(page).fill(text);
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await page.getByRole("button", { name: "Note actions" }).click();
    await page.getByRole("menuitem", { name: /Delete note/ }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
    await expect(page.getByTestId("capture-page")).toBeVisible();
    await page.reload();
    await expect(page.getByTestId("capture-page")).toBeVisible();
    await expect(page.getByRole("button", { name: new RegExp(text) })).toHaveCount(0);
  });

  test("L7 a recording uploads (no 415), and plays back under the production CSP", async ({ page }) => {
    const text = tag();
    await page.goto("/capture");
    await page.getByRole("button", { name: "New note" }).click();
    await noteBody(page).fill(text);
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await page.getByRole("button", { name: "Voice" }).click();
    await expect(page.getByTestId("recording-status")).toBeVisible();
    await page.waitForTimeout(2000);
    const uploaded = page.waitForResponse(
      (r) => r.request().method() === "POST" && /\/api\/v1\/captures\/[^/]+\/attachments$/.test(new URL(r.url()).pathname),
      { timeout: 30_000 },
    );
    await page.getByRole("button", { name: "Stop" }).click();
    const res = await uploaded;
    expect(res.status()).toBe(201);
    await expect(status(page)).toHaveText("Saved", { timeout: 30_000 });
    await back(page);
    await page.reload();
    await page.getByRole("button", { name: new RegExp(text) }).click();
    await page.getByRole("button", { name: "Play recording" }).click();
    const audio = page.getByTestId("note-audio");
    await expect(audio).toBeVisible({ timeout: 20_000 });
    await expect.poll(() => audio.evaluate((el: HTMLAudioElement) => el.readyState), { timeout: 20_000 }).toBeGreaterThanOrEqual(2);
    expect(await page.evaluate(() => (window as unknown as { __csp: string[] }).__csp)).toEqual([]);
  });

  test("L8 a note that is only a photo survives closing the editor", async ({ page }) => {
    await page.goto("/capture");
    await page.getByRole("button", { name: "New note" }).click();
    await photoInput(page).setInputFiles({ name: "dot.png", mimeType: "image/png", buffer: PNG_1X1 });
    await expect(status(page)).toHaveText("Saved", { timeout: 30_000 });
    await back(page);
    await expect(page.getByTestId("capture-page")).toBeVisible();
    const card = page.getByTestId("note-card").filter({ hasText: "Empty note" }).first();
    await expect(card).toBeVisible({ timeout: 20_000 });
    await expect(card.locator("svg").first()).toBeVisible(); // the paperclip with the count
    await page.reload();
    await expect(page.getByTestId("note-card").filter({ hasText: "Empty note" }).first()).toBeVisible({ timeout: 20_000 });
  });

  // What the server matches and how it orders is proven by test_capture_notes_search_live.py; this
  // is the journey: a list and a pinned note are saved, found again, and still so after a reload.
  test("L9 a checklist and a pinned note are saved, searched and kept across a reload", async ({ page }) => {
    const listWord = tag();
    const plain = tag();
    await page.goto("/capture");
    await page.getByRole("button", { name: "New note" }).click();
    await page.getByRole("button", { name: "Checklist" }).click();
    await page.getByRole("textbox", { name: "List item" }).fill(listWord);
    await page.getByRole("textbox", { name: "List item" }).press("Enter");
    await page.keyboard.type("second item");
    await page.getByRole("checkbox", { name: "Tick second item" }).click();
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await back(page);

    await page.getByRole("button", { name: "New note" }).click();
    await noteBody(page).fill(plain);
    await page.getByRole("button", { name: "Pin", exact: true }).click();
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    await back(page);

    await page.getByRole("textbox", { name: "Search your notes" }).fill(listWord);
    await expect(page.getByTestId("note-card")).toHaveCount(1);
    await expect(page.getByTestId("note-card")).toContainText("+ 1 ticked item");

    // A full load of the grid: pin and ticks come back from the server.
    await page.goto("/capture");
    await expect(
      page.getByRole("region", { name: "Pinned" }).getByRole("button", { name: new RegExp(`${plain}, pinned`) }),
    ).toBeVisible({ timeout: 20_000 });
    await page.getByRole("button", { name: new RegExp(listWord) }).click();
    await page.getByRole("button", { name: "1 ticked item" }).click();
    await expect(page.getByRole("checkbox", { name: "Untick second item" })).toBeChecked();
  });

  test("L10 a note with a link at Local only shows the quiet mark, and Why? names the privacy level", async ({ page }) => {
    const word = tag();
    await page.goto("/capture");
    await page.getByRole("button", { name: "New note" }).click();
    await noteBody(page).fill(`${word} https://example.org/article`);
    await expect(status(page)).toHaveText("Saved", { timeout: 20_000 });
    // The save itself writes the row (no job tick, no 20 s wait): the mark is there within seconds.
    await expect(page.getByTestId("note-link-mark")).toHaveText("Couldn't read this page", { timeout: 15_000 });
    await page.getByRole("button", { name: "Why?" }).click();
    await expect(page.getByTestId("note-link-why")).toContainText("Your privacy level keeps Lumogis from reading web pages");
    await expect(page.getByRole("link", { name: "Privacy settings" })).toHaveAttribute("href", "/settings/privacy");
  });
});
