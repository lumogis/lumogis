// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1011 — the Search page in a real browser, at desktop and phone width.
//
// What this spec does NOT prove, on purpose (the vacuous-test principle): matching, ranking, scope
// filtering and project membership are computed on the server and proven in pytest. The filter,
// request and status-line logic are Vitest cases (tests/features/memory/SearchPage.test.tsx). The
// responses here are MOCKS: this spec asserts only what the browser renders and where a result
// leads: both widths without sideways scrolling, a document that opens, Back to the same search,
// the two filters and 44 px targets on touch.
//
// LUM-977 Notes group: which notes match, and that they are the member's own, is the server's
// job (ADR 327, pytest); the captures mock below is a plain substring stand-in.

import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import { TOUCH_TARGET_ASSERTED, touchTargetProblems } from "./sweep";

const ENTITY_ID = "33333333-3333-4333-8333-333333333333";
const ENTITY_NAME = "Garage Roof Project";
const QUERY = "roof";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

function json(route: Route, body: unknown): Promise<void> {
  return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
}

const entityCard = {
  entity_id: ENTITY_ID,
  name: ENTITY_NAME,
  type: "PROJECT",
  aliases: ["roof repair"],
  summary: "The roof over the garage, quoted last spring.",
  sources: [],
  scope: "personal",
  owner_user_id: null,
  share_status: "personal",
  is_owner: true,
  version: 1,
};

interface MockNote {
  id: string;
  title: string | null;
  text: string;
}

const NOTES: MockNote[] = [{ id: "cap-roof-1", title: null, text: "Call the roofer about the garage roof on Monday." }];

function listItem(n: MockNote): Record<string, unknown> {
  return {
    id: n.id,
    capture_type: "text",
    title: n.title,
    text: n.text,
    url: null,
    status: "indexed",
    in_chat: true,
    pinned: false,
    recall_state: "current",
    learned: false,
    attachment_count: 0,
    transcript_count: 0,
    created_at: "2026-12-09T09:00:00Z",
    updated_at: "2026-12-09T09:00:00Z",
  };
}

/** The notes the Search page, the Notes page and the editor read. `down` fails the search. */
async function mockNotes(page: Page, opts: { down?: boolean } = {}): Promise<void> {
  await page.route(/\/api\/v1\/captures\/older-notes$/, (route) => json(route, { count: 0 }));
  await page.route(/\/api\/v1\/captures(\?.*)?$/, (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const q = new URL(route.request().url()).searchParams.get("q")?.toLowerCase() ?? "";
    if (q && opts.down) {
      return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "down" }) });
    }
    const list = NOTES.filter((n) => !q || `${n.title ?? ""} ${n.text}`.toLowerCase().includes(q));
    return json(route, { captures: list.map(listItem), total: list.length, limit: 30, offset: 0 });
  });
  await page.route(/\/api\/v1\/captures\/cap-roof-1$/, (route) => {
    if (route.request().method() !== "GET") return route.continue();
    return json(route, {
      ...listItem(NOTES[0]!),
      tags: null,
      learn_status: "never",
      learned_at: null,
      source_channel: "lumogis_web",
      attachments: [],
      transcripts: [],
    });
  });
}

const DOCUMENT_ID = 4200;
const PROJECT_ID = "44444444-4444-4444-8444-444444444444";
const PROJECT_NAME = "House repairs";

const documentHit = {
  document_id: DOCUMENT_ID,
  display_name: "Garage roof quote.pdf",
  file_path: "/library/Garage roof quote.pdf",
  file_type: "pdf",
  scope: "personal",
  is_owner: true,
  indexed_at: "2026-12-09T09:00:00Z",
  matched_in: ["name", "content"],
  name_highlights: [{ start: 7, end: 11 }],
  excerpt: `…the garage roof ${"was quoted last spring ".repeat(12)}…`,
  highlights: [{ start: 12, end: 16 }],
  projects: [{ project_id: PROJECT_ID, name: PROJECT_NAME }],
};

async function mockSearch(page: Page): Promise<void> {
  await page.route("**/api/v1/documents/search**", (route) =>
    json(route, { hits: [documentHit], degraded: false, reason: null }),
  );
  await page.route(`**/api/v1/documents/${DOCUMENT_ID}`, (route) =>
    json(route, {
      ...documentHit,
      chunk_count: 1,
      entity_count: 0,
      status: "indexed",
      error_message: null,
      file_hash: "deadbeef",
      entities: [],
      source_available: true,
    }),
  );
  await page.route(/\/api\/v1\/projects$/, (route) =>
    json(route, {
      projects: [
        {
          project_id: PROJECT_ID,
          name: PROJECT_NAME,
          instructions: "",
          scope: "personal",
          is_owner: true,
          chat_count: 0,
          file_count: 1,
          created_at: "2026-12-01T09:00:00Z",
          updated_at: "2026-12-01T09:00:00Z",
        },
      ],
    }),
  );
  await page.route("**/api/v1/conversations/search**", (route) => json(route, { results: [], next_cursor: null }));
  await page.route("**/api/v1/kg/search**", (route) => json(route, { entities: [entityCard] }));
  await page.route(`**/api/v1/kg/entities/${ENTITY_ID}`, (route) => json(route, entityCard));
}

const overflowPx = (page: Page): Promise<number> =>
  // `document.body` form on purpose: the `documentElement` form reads 0 under overflow-x: hidden.
  page.evaluate(() => document.body.scrollWidth - document.body.clientWidth);

async function openSearch(page: Page): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto("/search");
  await page.getByLabel("Search query").fill(QUERY);
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1011 search (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("S1 results render as links, marked, with no horizontal overflow", async ({ page }) => {
      await mockSearch(page);
      await mockNotes(page);
      await openSearch(page);

      const documents = page.getByRole("region", { name: "Document results" });
      await expect(documents.getByRole("link", { name: /Garage roof quote/ })).toBeVisible({ timeout: 15_000 });
      await expect(documents.locator("mark").first()).toHaveText("roof");
      await expect(page.getByRole("link", { name: new RegExp(`^${ENTITY_NAME}`) })).toBeVisible();
      await expect(page.getByRole("link", { name: /Call the roofer/ })).toBeVisible();
      expect(await overflowPx(page)).toBeLessThanOrEqual(1);
    });

    test("S2 a document opens, and Back returns to the same search", async ({ page }) => {
      await mockSearch(page);
      await mockNotes(page);
      await openSearch(page);

      await page.getByRole("link", { name: /Garage roof quote/ }).click({ timeout: 15_000 });
      await expect(page).toHaveURL(new RegExp(`/documents/${DOCUMENT_ID}$`));
      await page.goBack();
      await expect(page).toHaveURL(/\/search\?q=roof$/);
      await expect(page.getByLabel("Search query")).toHaveValue(QUERY);
    });

    test("S3 the kind and project filters live in the URL", async ({ page }) => {
      await mockSearch(page);
      await mockNotes(page);
      await openSearch(page);

      await page.getByTestId("search-kind-filter").getByRole("button", { name: "Documents" }).click();
      await expect(page).toHaveURL(/kind=documents/);
      await expect(page.getByRole("region", { name: "Note results" })).toHaveCount(0);
      await page.getByRole("combobox", { name: "Project" }).click();
      await page.getByRole("option", { name: PROJECT_NAME }).click();
      await expect(page).toHaveURL(new RegExp(`project=${PROJECT_ID}`));
      expect(await overflowPx(page)).toBeLessThanOrEqual(1);
    });

    test("S6 a matching note opens, and Back returns to the same search", async ({ page }) => {
      await mockSearch(page);
      await mockNotes(page);
      await openSearch(page);

      const notes = page.getByRole("region", { name: "Note results" });
      const note = notes.getByRole("link", { name: /Call the roofer/ });
      await expect(note).toBeVisible({ timeout: 15_000 });
      await expect(page).toHaveURL(/\/search\?q=roof$/);
      await note.click();
      await expect(page).toHaveURL(/\/capture\/cap-roof-1$/);
      await expect(page.getByLabel("Note", { exact: true })).toHaveValue(NOTES[0]!.text, { timeout: 15_000 });
      await page.getByRole("button", { name: "Back" }).click();

      await expect(page).toHaveURL(/\/search\?q=roof$/);
      await expect(page.getByLabel("Search query")).toHaveValue(QUERY);
      await expect(notes.getByRole("link", { name: /Call the roofer/ })).toBeVisible({ timeout: 15_000 });
    });

    test("S7 Show all in Notes opens the Notes page on the same words", async ({ page }) => {
      await mockSearch(page);
      await mockNotes(page);
      await openSearch(page);

      await page.getByRole("link", { name: "Show all in Notes" }).click({ timeout: 15_000 });
      await expect(page).toHaveURL(/\/capture\?q=roof$/);
      await expect(page.getByRole("textbox", { name: "Search your notes" })).toHaveValue(QUERY);
      await expect(page.getByRole("button", { name: /^Call the roofer/ })).toBeVisible({ timeout: 15_000 });
    });

    test("S8 a failing notes search says so and leaves the documents on screen", async ({ page }) => {
      await mockSearch(page);
      await mockNotes(page, { down: true });
      await openSearch(page);

      await expect(page.getByTestId("search-notes-error")).toContainText("Notes couldn't be searched right now.", {
        timeout: 15_000,
      });
      await expect(page.getByRole("link", { name: /Garage roof quote/ })).toBeVisible();
      expect(await overflowPx(page)).toBeLessThanOrEqual(1);
    });

    test("S5 an entry result opens its page", async ({ page }) => {
      await mockSearch(page);
      await openSearch(page);

      await page.getByRole("link", { name: new RegExp(`^${ENTITY_NAME}`) }).click({ timeout: 15_000 });
      await expect(page).toHaveURL(new RegExp(`/entities/${ENTITY_ID}$`));
    });
  });
}

test.describe("search at 390 (touch)", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("filters and results are at least 44 px", async ({ page }) => {
    await mockSearch(page);
    await mockNotes(page);
    await openSearch(page);

    // Hidden or 0 × 0 elements are skipped by the size check, so see a result first.
    await expect(page.getByRole("link", { name: /Garage roof quote/ })).toBeVisible({ timeout: 15_000 });
    const selector = `${TOUCH_TARGET_ASSERTED}, [data-testid=search-kind-filter] button, [role=combobox]`;
    expect(await touchTargetProblems(page, selector)).toEqual([]);
    expect(await overflowPx(page)).toBeLessThanOrEqual(1);
  });
});
