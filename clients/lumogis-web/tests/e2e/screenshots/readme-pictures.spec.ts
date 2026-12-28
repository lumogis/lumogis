// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The README's three pictures, taken from a real, running Lumogis with an invented
// household: branding/screenshots/{chat,library,phone}.png. Nothing is mocked; the
// answer in them is what the model really said. By hand, never in CI:
//   make web-readme-pictures
// Needs a fresh install (empty Library) and a smoke account at example.com.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test, type Browser, type BrowserContext, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage, smokeEmail } from "../smoke-auth";

const SPEC_DIR = path.dirname(fileURLToPath(import.meta.url));
const FIXTURE_DIR = path.join(SPEC_DIR, "fixtures");
const FIXTURES = fs.readdirSync(FIXTURE_DIR).filter((name) => name.endsWith(".md"));
const OUT_DIR = process.env.SCREENSHOTS_OUT_DIR
  ? path.resolve(process.env.SCREENSHOTS_OUT_DIR)
  : path.resolve(SPEC_DIR, "../../../../../branding/screenshots");

const QUESTION = "When does our home insurance run out?";
/** "30 June 2027" in the forms a model writes it. */
const RIGHT_ANSWER = /(30(th)?( of)? June,? 2027|June 30(th)?,? 2027)/i;
const MAX_BYTES = 500_000;
const DESKTOP = { viewport: { width: 1280, height: 800 } };
const PHONE = { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true };

interface Session {
  context: BrowserContext;
  page: Page;
  token: string;
}

/** Sign in, and refuse any account that is not an example one. */
async function signIn(browser: Browser, shape: typeof DESKTOP | typeof PHONE): Promise<Session> {
  const context = await browser.newContext({ ...shape, deviceScaleFactor: 2, colorScheme: "light" });
  const page = await context.newPage();
  const login = page.waitForResponse((r) => new URL(r.url()).pathname === "/api/v1/auth/login");
  await loginWithSmokeCredentials(page);
  const body = (await (await login).json()) as { access_token: string; user: { email: string } };
  expect(body.user.email, "pictures are only taken as an example.com account").toMatch(/@example\.com$/);
  return { context, page, token: body.access_token };
}

interface LibraryRow {
  display_name: string;
  status: string;
  in_flight_job_id?: number | null;
}

async function libraryRows({ page, token }: Session): Promise<LibraryRow[]> {
  const res = await page.request.get("/api/v1/documents", {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.ok(), "the Library could not be listed").toBe(true);
  const list = (await res.json()) as { documents: LibraryRow[]; has_more?: boolean };
  // A second page could hide a file that is not a fixture.
  expect(list.has_more ?? false, "the Library holds more than the fixtures").toBe(false);
  return list.documents;
}

/** Upload the fixtures that are missing and wait until every one is read. */
async function fillLibrary(session: Session): Promise<void> {
  const { page } = session;
  const present = (await libraryRows(session)).map((row) => row.display_name);
  const strangers = present.filter((name) => !FIXTURES.includes(name));
  expect(strangers, "the Library holds files that are not fixtures").toEqual([]);
  const missing = FIXTURES.filter((name) => !present.includes(name));
  await page.goto("/documents");
  await page.getByTestId("documents-page").waitFor();
  if (missing.length > 0) {
    await page
      .locator('[data-testid="document-upload-panel"] input[type="file"]')
      .setInputFiles(missing.map((name) => path.join(FIXTURE_DIR, name)));
  }
  await expect
    .poll(
      async () =>
        (await libraryRows(session))
          .filter((row) => row.status === "indexed" && !row.in_flight_job_id)
          .map((row) => row.display_name)
          .sort(),
      { message: "the fixtures were not all read", timeout: 600_000, intervals: [3_000] },
    )
    .toEqual([...FIXTURES].sort());
}

/** Write one picture, only of a page that has finished loading and shows no trouble. */
async function capture(page: Page, filename: string): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  const unfinished = page.locator(
    '[aria-busy="true"], [role="progressbar"], [role="alert"], .animate-pulse, [data-sonner-toast], ' +
      '[data-testid="documents-skeleton"], [data-testid="chat-typing-indicator"]',
  );
  await expect(unfinished.filter({ visible: true }), `${filename}: page not finished`).toHaveCount(0, {
    timeout: 60_000,
  });
  const png = await page.screenshot({ animations: "disabled", caret: "hide" });
  expect(png.byteLength, `${filename} is over ${MAX_BYTES} bytes`).toBeLessThanOrEqual(MAX_BYTES);
  fs.mkdirSync(OUT_DIR, { recursive: true });
  fs.writeFileSync(path.join(OUT_DIR, filename), png);
  console.log(`wrote ${path.join(OUT_DIR, filename)} (${png.byteLength} bytes)`);
}

/** Delete earlier chats this spec asked in, so the chat list in the picture holds one. */
async function forgetEarlierAsks({ page, token }: Session): Promise<void> {
  const headers = { Authorization: `Bearer ${token}` };
  const res = await page.request.get("/api/v1/conversations", { headers });
  expect(res.ok(), "the chats could not be listed").toBe(true);
  const { conversations } = (await res.json()) as {
    conversations: { conversation_id: string; title: string }[];
  };
  for (const chat of conversations.filter((c) => c.title === QUESTION)) {
    await page.request.delete(`/api/v1/conversations/${chat.conversation_id}`, { headers });
  }
}

/** Open the answer's "used N of yours" line, so the picture shows which files it used. */
async function showSources(page: Page): Promise<void> {
  const line = page.getByTestId("answer-line");
  await expect(line, "the answer shows no sources").toHaveAttribute("aria-expanded", "false");
  await line.click();
  await expect(page.getByTestId("answer-line-sources")).toBeVisible();
  await page.mouse.move(0, 0);
}

/** Ask in a new chat and wait for the whole answer, its sources and its follow-ups. */
async function ask(session: Session): Promise<string> {
  const { page } = session;
  await forgetEarlierAsks(session);
  await page.goto("/chat");
  await page.getByTestId("chat-page").waitFor();
  await page.getByLabel("Message", { exact: true }).fill(QUESTION);
  const followUps = page.waitForResponse(
    (r) => new URL(r.url()).pathname === "/api/v1/chat/followups",
    { timeout: 600_000 },
  );
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await (await followUps).finished();
  await expect(page.getByTestId("answer-footer")).toBeVisible();
  await showSources(page);
  const answer = await page.getByRole("article", { name: "assistant message" }).innerText();
  console.log(`--- answer ---\n${answer}\n---`);
  return answer;
}

test("readme pictures", async ({ browser }) => {
  test.skip(process.env.README_PICTURES !== "1", "Set README_PICTURES=1 to retake the README pictures.");
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.setTimeout(15 * 60_000);
  expect(smokeEmail, "pictures are only taken as an example.com account").toMatch(/@example\.com$/);

  const desktop = await signIn(browser, DESKTOP);
  await fillLibrary(desktop);

  let answer = await ask(desktop);
  if (!RIGHT_ANSWER.test(answer)) {
    console.log("first answer does not give the date; asking once more");
    answer = await ask(desktop);
  }
  // Still wrong is a finding to report, with the picture, not something to hide.
  if (!RIGHT_ANSWER.test(answer)) console.warn("FINDING: the answer does not give 30 June 2027");
  await expect(desktop.page).toHaveURL(/\/chat\/.+/);
  const chatPath = new URL(desktop.page.url()).pathname;
  await capture(desktop.page, "chat.png");

  await desktop.page.goto("/documents");
  await desktop.page.getByTestId("documents-page").waitFor();
  await expect(desktop.page.locator("li[data-document-id]")).toHaveCount(FIXTURES.length);
  await capture(desktop.page, "library.png");
  await desktop.context.close();

  const phone = await signIn(browser, PHONE);
  await phone.page.goto(chatPath);
  await showSources(phone.page);
  await capture(phone.page, "phone.png");
  await phone.context.close();
});
