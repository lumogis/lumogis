// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1147 — move a mail, take the offer, pick from the older mail, undo. Desktop and
// phone. Smoke login + page.route mocks, as in email_surface.spec.ts.

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import { expectNoPageHorizontalOverflow } from "./layout";

const SOURCE_ID = "11111111-1111-1111-1111-111111111111";
const SENDER = "office@greenhill-school.example";
const MAIL_ID = "sig-e2e-move-1";

interface Call {
  path: string;
  body: Record<string, unknown>;
}

/** `above`: how many mails are listed before the one that is moved. */
function installMocks(page: Page, above = 0): Call[] {
  const calls: Call[] = [];
  const json = (body: unknown, status = 200) => ({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });

  page.route("**/sources**", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    await route.fulfill(
      json({
        sources: [
          {
            id: SOURCE_ID,
            name: "Email (personal)",
            source_type: "imap",
            url: "imap://imap.example.com:993/personal",
            category: "email",
            active: true,
            poll_interval: 900,
            last_polled_at: "2026-12-20T00:00:00Z",
            last_signal_at: null,
            polling_active: true,
          },
        ],
        total: 1,
      }),
    );
  });

  page.route("**/signals**", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const triaged = route.request().url().includes("triaged=set");
    const mail = {
      signal_id: MAIL_ID,
      source_id: SOURCE_ID,
      title: "Sports day is Friday",
      from_addr: SENDER,
      from_display: "Greenhill School",
      content_summary: "Gates open at 9.",
      category: "updates",
      category_label: "Updates",
      top_category: "updates",
      top_category_label: "Updates",
      importance_score: 0.9,
      created_at: "2026-12-20T09:00:00Z",
      published_at: "2026-12-20T09:00:00Z",
      triage_status: null,
    };
    const rows = triaged
      ? []
      : [
          ...Array.from({ length: above }, (_, i) => ({
            ...mail,
            signal_id: `sig-e2e-above-${i}`,
            title: `Older notice ${i}`,
          })),
          mail,
        ];
    await route.fulfill(json({ signals: rows, total: rows.length, next_before: null }));
  });

  page.route("**/api/v1/me/email-taxonomy", async (route) => {
    const category = (slug: string, label: string, parent = "") => ({
      slug,
      label,
      parent,
      enabled: true,
      is_custom: false,
      is_protected: false,
      sort: 0,
      hint: "",
    });
    await route.fulfill(
      json({
        categories: [
          category("admin", "Admin"),
          category("updates", "Updates"),
          category("school", "School", "admin"),
        ],
      }),
    );
  });

  page.route("**/api/v1/me/email/moves**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace("/api/v1/me/email/", "");
    if (route.request().method() === "POST") {
      const body = (route.request().postDataJSON() ?? {}) as Record<string, unknown>;
      calls.push({ path, body });
      if (path === "moves") {
        const step = body.after_step ? 8 : 7;
        return route.fulfill(json({ steps: [step], moved: 1, skipped: [] }));
      }
      if (path.endsWith("/undo")) {
        return route.fulfill(json({ undone: 1, kept: 0, rules: [] }, 202));
      }
      return route.fulfill(json({ rule_id: "moved_e2e" }));
    }
    await route.fulfill(
      json({
        sender: SENDER,
        domain: "greenhill-school.example",
        future: true,
        folder: "Admin",
        mails: [
          {
            signal_id: "sig-e2e-move-old",
            from_addr: SENDER,
            title: "Term dates for next year, with a rather long subject line to wrap",
            date: "2026-12-01T09:00:00Z",
            files: true,
          },
        ],
        more: false,
        checked: true,
      }),
    );
  });
  return calls;
}

async function moveAndUndo(page: Page): Promise<void> {
  const calls = installMocks(page);
  await loginWithSmokeCredentials(page);
  await page.goto("/email");

  const card = page.getByTestId(`email-card-${MAIL_ID}`);
  await card.getByRole("button", { name: "Move", exact: true }).click();
  await page.getByRole("menuitemradio", { name: "Admin" }).click();

  const offer = page.getByTestId("move-offer");
  await expect(offer).toContainText("Moved to Admin.");
  await expect(offer).toContainText(`Do the same with other mail from ${SENDER}?`);
  await offer.getByRole("checkbox", { name: "The older mail too" }).click();
  await offer.getByRole("button", { name: "Yes, do that" }).click();

  await expect(offer.getByTestId("move-older-list")).toContainText("Term dates");
  await expect(offer).toContainText("It leaves your inbox for the folder Admin.");
  await expectNoPageHorizontalOverflow(page);
  // The rule is made; no older mail has moved yet.
  expect(calls.map((c) => c.path)).toEqual(["moves", "moves/7/rule"]);

  await offer.getByRole("button", { name: "Move 1 mail" }).click();
  await expect(offer).toContainText("Moved 1 more mail to Admin.");
  await offer.getByRole("button", { name: "Undo" }).click();
  await expect(offer).toContainText("Undone.");
  expect(calls.slice(2).map((c) => c.path)).toEqual(["moves", "moves/8/undo", "moves/7/undo"]);
}

async function moveFarDownTheList(page: Page): Promise<void> {
  installMocks(page, 30);
  await loginWithSmokeCredentials(page);
  await page.goto("/email");

  await page.getByTestId(`email-card-${MAIL_ID}`).getByRole("button", { name: "Move" }).click();
  await page.getByRole("menuitemradio", { name: "Admin" }).click();

  const offer = page.getByTestId("move-offer");
  await expect(offer).toBeInViewport();
  await expect(offer).toBeFocused();
}

test.describe("move a mail (LUM-1147)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("move, offer, older list, undo", async ({ page }) => {
    await moveAndUndo(page);
  });

  test("the offer comes into view from far down the list", async ({ page }) => {
    await moveFarDownTheList(page);
  });
});

test.describe("move a mail on a phone (LUM-1147)", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("move, offer, older list, undo", async ({ page }) => {
    await moveAndUndo(page);
  });

  test("the offer comes into view from far down the list", async ({ page }) => {
    await moveFarDownTheList(page);
  });
});
