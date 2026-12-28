// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1030 — "Ask about this document", in a real browser at desktop and phone width: the
// button on a document page opens a new chat with the document attached and ready, and the
// old `/documents/:id/chat` address lands in the same place. (This replaces the old document
// chat spec; the separate document chat is gone.)
//
// Hybrid pattern (as documents.spec.ts): a real smoke login, with `GET /api/v1/documents/:id`,
// `POST /api/v1/chat/attachments/library`, `/api/v1/chat/completions` and the lists the chat
// page reads MOCKED. What Core decides is NOT claimed here, because a mocked route can only
// echo what the test put in it (the vacuous-test principle): who may attach which document,
// that the text is read again on every turn, that the owner of a shared document reads it once,
// and that an unshared or deleted document drops out. Those are server logic, proved in pytest
// (test_chat_attachments_library.py, test_chat_attachments_library_text.py, the live
// test_document_share_projection_live.py). This spec asserts only browser behaviour: the
// navigation, the chip, and the request body the page sends (`attachment_ids`, no `document_id`).

import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const DOCUMENT_ID = 123;
const ATTACHMENT_ID = "att-lib-1";
const TITLE = "Tenancy agreement.pdf";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const json = (body: unknown, status = 200) => ({
  status,
  contentType: "application/json",
  body: JSON.stringify(body),
});

interface Captured {
  libraryPosts: Array<Record<string, unknown>>;
  completions: Array<Record<string, unknown>>;
}

async function mock(page: Page): Promise<Captured> {
  const seen: Captured = { libraryPosts: [], completions: [] };
  await page.route("**/api/v1/models", (r) =>
    r.fulfill(json({ models: [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true }] })),
  );
  await page.route("**/api/v1/ingest/limits", (r) =>
    r.fulfill(
      json({
        max_file_bytes: 200 * 1024 * 1024,
        max_image_bytes: 20 * 1024 * 1024,
        max_image_pixels: 40_000_000,
        document_extensions: [".txt", ".pdf", ".md"],
        image_extensions: [".jpg", ".png"],
        image_mime_types: ["image/jpeg", "image/png"],
        ocr_enabled: true,
        max_attachments_per_message: 10,
        chat_ocr_max_pages: 20,
      }),
    ),
  );
  await page.route(`**/api/v1/documents/${DOCUMENT_ID}`, (r) =>
    r.request().method() === "GET"
      ? r.fulfill(
          json({
            document_id: DOCUMENT_ID,
            display_name: TITLE,
            file_path: `/uploads/u/${TITLE}`,
            file_type: ".pdf",
            chunk_count: 3,
            entity_count: 0,
            scope: "personal",
            status: "indexed",
            indexed_at: null,
            error_message: null,
            file_hash: "h",
            entities: [],
            source_available: true,
          }),
        )
      : r.continue(),
  );
  await page.route("**/api/v1/chat/attachments/library", (r: Route) => {
    seen.libraryPosts.push(r.request().postDataJSON() as Record<string, unknown>);
    return r.fulfill(
      json(
        {
          attachment_id: ATTACHMENT_ID,
          filename: TITLE,
          kind: "document",
          mime_type: "application/pdf",
          size_bytes: 0,
          status: "ready",
          error: null,
          has_text: true,
          text_truncated: false,
          ocr_pages_skipped: 0,
          pages_read_limit: null,
          source: "library",
        },
        201,
      ),
    );
  });
  await page.route("**/api/v1/chat/completions", (r: Route) => {
    seen.completions.push(r.request().postDataJSON() as Record<string, unknown>);
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "mock-a" };
    const events = [
      { ...base, choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: { content: "The deposit is 1,200." }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
    ];
    const sse = [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join("");
    return r.fulfill({ status: 200, contentType: "text/event-stream", body: sse });
  });
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (r) =>
    r.fulfill(json({ conversations: [], next_cursor: null })),
  );
  await page.route("**/api/v1/chat/followups", (r) => r.fulfill(json({ suggestions: [], skipped: null })));
  return seen;
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1030 ask about a document (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("the button opens a new chat with the document attached, and the send names its attachment", async ({
      page,
    }) => {
      const seen = await mock(page);
      await loginWithSmokeCredentials(page);
      await page.goto(`/documents/${DOCUMENT_ID}`);
      await expect(page.getByTestId("document-detail")).toBeVisible({ timeout: 15_000 });

      await page.getByTestId("document-ask").click();
      await expect(page).toHaveURL(/\/chat(\?.*)?$/);
      const chip = page.getByTestId("attachment-chip");
      await expect(chip).toHaveCount(1, { timeout: 15_000 });
      await expect(chip).toContainText(TITLE);
      await expect(chip).toHaveAttribute("data-phase", "ready");
      expect(seen.libraryPosts).toEqual([{ document_id: DOCUMENT_ID }]);
      // The page never sends by itself.
      expect(seen.completions).toHaveLength(0);

      await page.getByLabel("Message", { exact: true }).fill("What is the deposit?");
      await page.getByRole("button", { name: "Send", exact: true }).click();
      await expect(page.getByText("The deposit is 1,200.", { exact: true })).toBeVisible({ timeout: 15_000 });
      expect(seen.completions).toHaveLength(1);
      const body = seen.completions[0]!;
      expect(body.attachment_ids).toEqual([ATTACHMENT_ID]);
      expect(body).not.toHaveProperty("document_id");
    });

    test("the old document chat address opens the same chat", async ({ page }) => {
      const seen = await mock(page);
      await loginWithSmokeCredentials(page);
      await page.goto(`/documents/${DOCUMENT_ID}/chat`);
      await expect(page).toHaveURL(/\/chat(\?.*)?$/);
      await expect(page.getByTestId("attachment-chip")).toHaveCount(1, { timeout: 15_000 });
      expect(seen.libraryPosts).toEqual([{ document_id: DOCUMENT_ID }]);
    });
  });
}
