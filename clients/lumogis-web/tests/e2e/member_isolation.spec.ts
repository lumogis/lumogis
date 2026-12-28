// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1011 — member isolation in the browser, live with no mocks, at desktop and phone width:
// the admin has a personal chat and a personal document, the member has their own, and the
// member's browser shows only the member's.
//
// Every negative assertion has a positive control, so a page that shows nothing cannot pass:
//   * the admin sees the item first (I1), and
//   * the member's OWN item is visible on the same page before the admin's is checked absent
//     (I2, I3), which rules out a list that has not loaded or a closed 390 px sheet.
//
// Why the document rows are SEEDED, not uploaded: the CI lane's slim stack has no embedder (no
// Ollama), and ingest embeds before it inserts into `file_index`, so a real upload never becomes
// a document row there. `seedPersonalDocumentRow` (e2e-postgres.ts) writes the zero-chunk row
// directly. Upload and ask is covered by the route-mocked ingest_upload_progress, documents and
// library_attachment specs, and ingest itself by pytest. Giving the lane an embedder is Later in
// LUM-1011.
//
// What this spec does NOT prove, on purpose (the vacuous-test principle): the access rule itself.
// That is proven at API and database level in orchestrator/tests/test_two_user_isolation.py,
// orchestrator/tests/integration/test_two_user_conversation_isolation_live.py,
// test_two_user_qdrant_isolation_live.py and test_household_sharing.py. This spec proves the
// browser follows it: lists and a direct document URL.
//
// Mutation check (by hand, not committed): reassign the admin's `sessions` row to the member with
// `UPDATE ... SET user_id = <member id>` and I2 must fail; do the same with the admin
// `file_index` row for I3.

import { test, expect, type Browser, type Page } from "@playwright/test";

import { seedPersonalDocumentRow } from "./e2e-postgres";
import { createEndedSession } from "./session-harness";
import { adminCreds, hasTwoUserCreds, loginAs, memberCreds, twoUserCredsSkipMessage } from "./two-user-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

/** On a phone the chat list opens in a sheet behind "Chats"; on a wide screen it is already there. */
async function openChatListIfCollapsed(page: Page): Promise<void> {
  const chats = page.getByRole("button", { name: "Chats" });
  if (await chats.isVisible().catch(() => false)) await chats.click();
}

/**
 * The row that is on screen. At 390 px the wide-screen sidebar is hidden but still in the DOM
 * beside the "Chats" sheet, so a bare `[data-conversation-id]` locator matches twice. Only the
 * positive controls use this; the negative checks look at every row, hidden or not.
 */
function visibleChatRow(page: Page, text: string) {
  return page.locator("[data-conversation-id]:visible").filter({ hasText: text });
}

async function signedInChat(page: Page, email: string, password: string): Promise<void> {
  await loginAs(page, email, password);
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
  await openChatListIfCollapsed(page);
}

async function seedChat(browser: Browser, vp: { width: number; height: number }, email: string, password: string, text: string) {
  const context = await browser.newContext({ viewport: vp });
  try {
    const page = await context.newPage();
    await loginAs(page, email, password);
    await createEndedSession(page, {
      messages: [
        { role: "user", content: text },
        { role: "assistant", content: "Noted." },
      ],
      maxAttempts: 120,
      intervalMs: 1000,
    });
  } finally {
    await context.close();
  }
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1011 member isolation (${vp.label})`, () => {
    test.describe.configure({ mode: "serial", timeout: 240_000 });
    test.use({ viewport: vp.size });
    test.skip(!hasTwoUserCreds, twoUserCredsSkipMessage);

    // Fresh per run of the serial group (set in beforeAll), so `--repeat-each` never meets old rows.
    let marker = "";
    let adminChat = "";
    let memberChat = "";
    let adminDoc = "";
    let memberDoc = "";
    let adminDocumentId = "";

    test.beforeAll(async ({ browser }) => {
      test.setTimeout(300_000);
      marker = `iso-${vp.label}-${Date.now()}`;
      adminChat = `${marker}-admin chat`;
      memberChat = `${marker}-member chat`;
      adminDoc = `${marker}-admin.md`;
      memberDoc = `${marker}-member.md`;
      adminDocumentId = "";
      await seedChat(browser, vp.size, adminCreds.email, adminCreds.password, adminChat);
      await seedChat(browser, vp.size, memberCreds.email, memberCreds.password, memberChat);
      seedPersonalDocumentRow(adminCreds.email, `/e2e/${adminDoc}`);
      seedPersonalDocumentRow(memberCreds.email, `/e2e/${memberDoc}`);
    });

    test("I1 admin sees own chat and document (positive control)", async ({ page }) => {
      await signedInChat(page, adminCreds.email, adminCreds.password);
      await expect(visibleChatRow(page, adminChat)).toBeVisible({ timeout: 30_000 });

      await page.goto("/documents");
      const link = page.getByRole("link", { name: new RegExp(`${marker}-admin`) });
      await expect(link).toBeVisible({ timeout: 30_000 });
      const href = await link.getAttribute("href");
      adminDocumentId = (href ?? "").split("/").pop() ?? "";
      expect(adminDocumentId).toMatch(/^\d+$/);
    });

    test("I2 member's chat list shows the member's own chat, then not the admin's", async ({ page }) => {
      await signedInChat(page, memberCreds.email, memberCreds.password);
      // Member-side positive signal first: the list has loaded and is open.
      await expect(visibleChatRow(page, memberChat)).toBeVisible({ timeout: 30_000 });
      await expect(page.locator("[data-conversation-id]").filter({ hasText: adminChat })).toHaveCount(0);
      await expect(page.getByText(adminChat)).toHaveCount(0);
    });

    test("I3 member's documents list shows the member's own document, then not the admin's", async ({ page }) => {
      await loginAs(page, memberCreds.email, memberCreds.password);
      await page.goto("/documents");
      await expect(page.getByRole("link", { name: new RegExp(`${marker}-member`) })).toBeVisible({
        timeout: 30_000,
      });
      await expect(page.getByRole("link", { name: new RegExp(`${marker}-admin`) })).toHaveCount(0);
      await expect(page.getByText(new RegExp(`${marker}-admin`))).toHaveCount(0);
    });

    test('I4 member opening the admin\'s document URL sees "Document not found"', async ({ page }) => {
      expect(adminDocumentId, "I1 must have read the admin document id").toMatch(/^\d+$/);
      await loginAs(page, memberCreds.email, memberCreds.password);
      await page.goto(`/documents/${adminDocumentId}`);
      // Wait for the not-found state first, so the absence check below is not a page still loading.
      await expect(page.getByText("Document not found")).toBeVisible({ timeout: 30_000 });
      await expect(page.getByText(new RegExp(`${marker}-admin`))).toHaveCount(0);
    });
  });
}
