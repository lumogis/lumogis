// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-160 — Playwright smoke for /documents library UI.
// LUM-157 — single-user household share lifecycle (publish → badge → filter → unpublish).
// Requires live stack + smoke credentials (same contract as chat-conversation-history.spec.ts).

import { test, expect, type Page, type Route } from "@playwright/test";

import {
  hasSmokeCreds,
  loginWithSmokeCredentials,
  smokeCredsSkipMessage,
} from "./smoke-auth";

test.describe("documents library", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test.beforeEach(async ({ page }) => {
    await loginWithSmokeCredentials(page);
  });

  test("library route renders empty or list state", async ({ page }) => {
    await page.goto("/documents");
    // Empty-state copy lives inside documents-page; `.or(getByText(...))` matches
    // both and trips Playwright strict mode when the library is empty.
    await expect(page.getByTestId("documents-page")).toBeVisible({
      timeout: 15_000,
    });
  });
});

/** The Family tab shows only when somebody else can see Family; the smoke account is alone. */
async function mockSecondFamilyMember(page: Page): Promise<void> {
  await page.route("**/api/v1/me/shell", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), family_with: ["Ben"] } });
  });
}

test.describe("documents library paging and name search", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("Show more brings the next page, and an empty name search keeps the controls", async ({ page }) => {
    const row = (id: number, name: string) => ({
      document_id: id,
      display_name: name,
      file_path: `/library/${name}`,
      file_type: "pdf",
      chunk_count: 1,
      entity_count: 0,
      scope: "personal",
      status: "indexed",
      indexed_at: "2026-07-06T12:00:00+00:00",
      error_message: null,
    });
    await page.route(/\/api\/v1\/documents(\?.*)?$/, async (route) => {
      const params = new URL(route.request().url()).searchParams;
      const body = params.get("q")
        ? { documents: [], has_more: false }
        : params.get("offset") === "50"
          ? { documents: [row(2, "older.pdf")], has_more: false }
          : { documents: [row(1, "newer.pdf")], has_more: true };
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    });
    await mockSecondFamilyMember(page);
    await loginWithSmokeCredentials(page);
    await page.goto("/documents");

    await page.getByRole("button", { name: "Show more" }).click({ timeout: 15_000 });
    await expect(page.getByText("older.pdf")).toBeVisible();
    await expect(page.getByRole("button", { name: "Show more" })).toHaveCount(0);

    await page.getByRole("searchbox", { name: "Search documents by name" }).fill("zzz");
    await expect(page.getByTestId("documents-no-match")).toBeVisible({ timeout: 15_000 });
    await expect(page.getByTestId("documents-shared-filter")).toBeVisible();
    expect(await page.evaluate(() => document.body.scrollWidth - document.body.clientWidth)).toBeLessThanOrEqual(1);
  });
});

// ---------------------------------------------------------------------------
// LUM-157 — household document sharing lifecycle.
//
// Hybrid pattern (same as library_attachment.spec.ts / ingest_upload_progress.spec.ts):
// real smoke login + stateful page.route mocks for the documents + publish routes,
// so the full owner UI flow — confirm-then-share, "Shared" badge, "Shared with
// household" filter, and unshare-reverts — is asserted deterministically without a
// live share_document job, Qdrant projection, or a second household member.
// (Two-user cross-visibility is proven in the core 1.5.10 pytest integration test.)

const SHARED_DOC_ID = 4157;
const OTHER_DOC_ID = 4158;
const SHARED_DOC_NAME = "Household budget 2026.pdf";
const OTHER_DOC_NAME = "Private notes.md";

type ShareStatus = "personal" | "sharing" | "shared" | "unsharing" | "partial";

interface ShareMockState {
  sharedStatus: ShareStatus;
}

function summary(
  documentId: number,
  displayName: string,
  shareStatus: ShareStatus,
): Record<string, unknown> {
  return {
    document_id: documentId,
    display_name: displayName,
    file_path: `/library/${displayName}`,
    file_type: displayName.split(".").pop() ?? "txt",
    chunk_count: 3,
    entity_count: 0,
    scope: "personal",
    status: "indexed",
    indexed_at: "2026-07-06T12:00:00+00:00",
    error_message: null,
    share_status: shareStatus,
    in_flight_share_job_id: null,
    is_owner: true,
  };
}

function detail(
  documentId: number,
  displayName: string,
  shareStatus: ShareStatus,
): Record<string, unknown> {
  return {
    ...summary(documentId, displayName, shareStatus),
    file_hash: "deadbeef",
    entities: [],
    source_available: true,
  };
}

async function mockShareRoutes(page: Page, state: ShareMockState): Promise<void> {

  // List — the shared doc (current lifecycle state) + a control personal doc.
  await page.route(/\/api\/v1\/documents(\?.*)?$/, async (route: Route) => {
    if (route.request().method() !== "GET") {
      await route.continue();
      return;
    }
    // "Shared with the household" is filtered on the server.
    const sharedOnly = new URL(route.request().url()).searchParams.get("shared") === "true";
    const rows = [
      summary(SHARED_DOC_ID, SHARED_DOC_NAME, state.sharedStatus),
      summary(OTHER_DOC_ID, OTHER_DOC_NAME, "personal"),
    ];
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        documents: sharedOnly ? rows.filter((r) => r.share_status === "shared") : rows,
        has_more: false,
      }),
    });
  });

  // Publish / unpublish the shared doc — 202 + job id; flip the mock lifecycle
  // state so the subsequent list/detail refetch reflects the new share status.
  await page.route(
    `**/api/v1/documents/${SHARED_DOC_ID}/publish`,
    async (route: Route) => {
      const method = route.request().method();
      if (method === "POST") {
        state.sharedStatus = "shared";
        await route.fulfill({
          status: 202,
          contentType: "application/json",
          body: JSON.stringify({
            document_id: SHARED_DOC_ID,
            job_id: 7157,
            share_status: "sharing",
          }),
        });
        return;
      }
      if (method === "DELETE") {
        state.sharedStatus = "personal";
        await route.fulfill({
          status: 202,
          contentType: "application/json",
          body: JSON.stringify({
            document_id: SHARED_DOC_ID,
            job_id: 7158,
            share_status: "unsharing",
          }),
        });
        return;
      }
      await route.continue();
    },
  );

  // Detail — exact id path (glob * is one segment; /publish above is more specific).
  await page.route(`**/api/v1/documents/${SHARED_DOC_ID}`, async (route: Route) => {
    if (route.request().method() !== "GET") {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(detail(SHARED_DOC_ID, SHARED_DOC_NAME, state.sharedStatus)),
    });
  });
}

test.describe("LUM-157 household document sharing (/documents)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("owner shares a document: confirm → badge → filter → unshare reverts", async ({
    page,
  }) => {
    const state: ShareMockState = { sharedStatus: "personal" };
    await mockShareRoutes(page, state);
    await mockSecondFamilyMember(page);
    await loginWithSmokeCredentials(page);

    const sharedRow = () => page.locator(`li[data-document-id="${SHARED_DOC_ID}"]`);
    const otherRow = () => page.locator(`li[data-document-id="${OTHER_DOC_ID}"]`);
    const filter = () => page.getByTestId("documents-shared-filter");
    const showShared = () => filter().getByRole("button", { name: "Family" }).click();
    const showAll = () => filter().getByRole("button", { name: "All" }).click();

    // Library: both docs listed; the target starts "Only you".
    await page.goto("/documents");
    await expect(page.getByTestId("documents-page")).toBeVisible({ timeout: 15_000 });
    await expect(sharedRow()).toContainText("Only you");

    // Filter before sharing: nothing shared yet → empty-Family message, both hidden.
    await showShared();
    await expect(page.getByTestId("documents-family-empty")).toBeVisible();
    await showAll();

    // Detail: owner sees the interactive toggle, unchecked + "Personal".
    await page.goto(`/documents/${SHARED_DOC_ID}`);
    await expect(page.getByRole("heading", { name: SHARED_DOC_NAME })).toBeVisible({
      timeout: 15_000,
    });
    const toggle = page.getByTestId("share-toggle");
    const shareSwitch = toggle.getByRole("switch");
    await expect(shareSwitch).not.toBeChecked();
    await expect(toggle).toContainText("Personal");

    // Share: confirm in the dialog → flips to "Shared".
    await shareSwitch.click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Share", exact: true }).click();
    await expect(shareSwitch).toBeChecked({ timeout: 15_000 });
    await expect(toggle).toContainText("Shared");
    await expect(
      page.getByText("Everyone in your household can find and read this."),
    ).toBeVisible();

    // Library row now reads "Family"; the filter keeps only the shared doc.
    await page.goto("/documents");
    await expect(sharedRow()).toContainText("Family", { timeout: 15_000 });
    await showShared();
    await expect(sharedRow()).toBeVisible();
    await expect(otherRow()).toHaveCount(0);
    await showAll();

    // Unshare: switch is checked (no confirm on unshare) → reverts to "Personal".
    await page.goto(`/documents/${SHARED_DOC_ID}`);
    await expect(shareSwitch).toBeChecked({ timeout: 15_000 });
    await shareSwitch.click();
    await expect(shareSwitch).not.toBeChecked({ timeout: 15_000 });
    await expect(toggle).toContainText("Personal");
    await expect(
      page.getByText("Everyone in your household can find and read this."),
    ).toHaveCount(0);

    // Library reverts; the filter now shows the empty-shared state again.
    await page.goto("/documents");
    await expect(sharedRow()).toContainText("Only you", { timeout: 15_000 });
    await showShared();
    await expect(page.getByTestId("documents-family-empty")).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// LUM-724 — one library over three stores.
//
// The plan originally deferred Playwright here on the grounds that the harness
// did not exist. Review showed that premise was false — this file is the
// harness — so the deferral was withdrawn and these cases written.
//
// What they guard is the failure the whole chunk exists to remove: a paperless
// document or a filed attachment rendering as a BARE INTEGER, because
// `display_name` was derived from `Path(logical_path).name`. Unit tests cover
// the derivation; only an end-to-end pass proves the value survives the API,
// the client cache and the renderer without something in between re-deriving it
// — which is exactly what happened three times in review, on three surfaces.
//
// Same hybrid pattern as the LUM-157 block above: real smoke login, mocked
// document routes.

const PAPERLESS_DOC_ID = 4159;
const ATTACHMENT_DOC_ID = 4160;
const PAPERLESS_TITLE = "Electricity bill 2026";
const ATTACHMENT_TITLE = "invoice.pdf";

function externalSummary(
  documentId: number,
  displayName: string,
  filePath: string,
): Record<string, unknown> {
  return {
    document_id: documentId,
    display_name: displayName,
    file_path: filePath,
    file_type: "pdf",
    chunk_count: 3,
    entity_count: 0,
    scope: "personal",
    status: "indexed",
    indexed_at: "2026-07-06T12:00:00+00:00",
    error_message: null,
    share_status: "personal",
    in_flight_share_job_id: null,
    is_owner: true,
  };
}

async function mockExternalLibrary(page: Page): Promise<void> {
  const rows = [
    externalSummary(
      PAPERLESS_DOC_ID,
      PAPERLESS_TITLE,
      "paperless://src-uuid/documents/42",
    ),
    externalSummary(
      ATTACHMENT_DOC_ID,
      ATTACHMENT_TITLE,
      "email-attachment://src-uuid/sig-uuid/0",
    ),
  ];

  await page.route(/\/api\/v1\/documents(\?.*)?$/, async (route: Route) => {
    if (route.request().method() !== "GET") {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ documents: rows }),
    });
  });

  for (const row of rows) {
    await page.route(
      `**/api/v1/documents/${row.document_id}`,
      async (route: Route) => {
        if (route.request().method() !== "GET") {
          await route.continue();
          return;
        }
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ ...row, source_available: false, entities: [] }),
        });
      },
    );
  }
}

test.describe("LUM-724 — external documents in the library", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test.beforeEach(async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await mockExternalLibrary(page);
  });

  test("external documents are listed by name, never as a bare number", async ({ page }) => {
    await page.goto("/documents");

    await expect(page.getByText(PAPERLESS_TITLE)).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText(ATTACHMENT_TITLE)).toBeVisible();
    // `Path('paperless://src-uuid/documents/42').name` is '42'. Asserted as an
    // absence so any regression in the derivation is caught, not just this one.
    await expect(page.getByRole("link", { name: /^42$/ })).toHaveCount(0);
    await expect(page.getByRole("link", { name: /^0$/ })).toHaveCount(0);
  });

  test("each external row says where it came from", async ({ page }) => {
    await page.goto("/documents");

    await expect(page.getByTestId("document-origin").first()).toBeVisible({
      timeout: 15_000,
    });
    await expect(page.getByText("From paperless")).toBeVisible();
    await expect(page.getByText("From email")).toBeVisible();
  });

  test("the DETAIL page agrees with the list", async ({ page }) => {
    // The renderer that two review rounds missed: `get_document` derived its own
    // name from its own SELECT. Finding a document by title and opening a page
    // called "42" is worse than consistent breakage.
    await page.goto(`/documents/${PAPERLESS_DOC_ID}`);

    await expect(page.getByText(PAPERLESS_TITLE)).toBeVisible({ timeout: 15_000 });
  });

  test("sharing is explained rather than offered and then refused", async ({ page }) => {
    // The server answers 409 either way; a control that fails on click is worse
    // than one that says why first, and the reason is not guessable.
    await page.goto(`/documents/${PAPERLESS_DOC_ID}`);

    await expect(page.getByTestId("share-unavailable")).toBeVisible({ timeout: 15_000 });
  });

  test("re-ingest names the upstream system instead of failing", async ({ page }) => {
    await page.goto(`/documents/${ATTACHMENT_DOC_ID}`);

    await expect(page.getByTestId("reingest-unavailable")).toBeVisible({ timeout: 15_000 });
  });
});
