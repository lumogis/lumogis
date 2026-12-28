// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1145 — labels and rules in your own words: type, check, save; accept a suggested
// label. Desktop and phone. Smoke login + page.route mocks, as in email_moves.spec.ts.

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import { expectNoPageHorizontalOverflow } from "./layout";

interface Call {
  path: string;
  body: Record<string, unknown>;
}

function installMocks(page: Page): Call[] {
  const calls: Call[] = [];
  const json = (body: unknown, status = 200) => ({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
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
  const address = (value: string, name: string, mails: number, kind = "sender") => ({
    kind,
    value,
    name,
    mails,
  });
  const place = (label: string, extra: Record<string, unknown>) => ({
    slug: null,
    on: true,
    label,
    parent: "admin",
    senders: [],
    values: [],
    words: [],
    about: "",
    ...extra,
  });

  // The Categories and labels section shows once a mailbox is connected.
  page.route("**/api/v1/me/shell", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), email_connected: true },
    });
  });
  page.route("**/api/v1/me/email-taxonomy", (route) =>
    route.fulfill(
      json({
        categories: [
          category("family_personal", "People"),
          category("admin", "Admin"),
          category("school", "School", "admin"),
        ],
      }),
    ),
  );
  page.route("**/api/v1/me/email-classification-rules", (route) =>
    route.fulfill(json({ rules: [] })),
  );
  page.route("**/api/v1/me/email/label-suggestions", (route) =>
    route.fulfill(
      json({
        suggestions: [
          {
            key: "health",
            label: "Health",
            parent: "admin",
            about: "doctors, dentists and pharmacies",
            match: null,
            mails: 12,
            senders: ["Dr Weber", "Dental Care"],
            from_label: null,
          },
        ],
      }),
    ),
  );
  page.route("**/api/v1/me/email/label-suggestions/turn-down", (route) => {
    calls.push({ path: "turn-down", body: route.request().postDataJSON() });
    return route.fulfill({ status: 204 });
  });
  page.route("**/api/v1/me/email/own-words/**", async (route) => {
    const path = new URL(route.request().url()).pathname.split("/own-words/")[1];
    const body = (route.request().postDataJSON() ?? {}) as Record<string, unknown>;
    calls.push({ path, body });
    if (path === "older") {
      return route.fulfill(json({ folder: null, mails: [], more: false, checked: true }));
    }
    if (path === "save") {
      const rules = body.rules as { match: unknown; slug: string }[];
      return route.fulfill(
        json({
          rules: rules.map((r, i) => ({ rule_id: `own_${i}`, match: r.match, category: r.slug })),
        }),
      );
    }
    const text = String(body.text);
    if (text.startsWith("Everything")) {
      return route.fulfill(
        json({
          places: [
            place("School", {
              slug: "school",
              senders: [
                {
                  said: "the school",
                  picks: [
                    address(
                      "greenhill-primary-school.example",
                      "Greenhill Primary School",
                      41,
                      "domain",
                    ),
                  ],
                },
              ],
            }),
          ],
          note: null,
        }),
      );
    }
    if (text.startsWith("Bills")) {
      return route.fulfill(
        json({
          places: [
            place("House", {
              senders: [
                {
                  said: "the energy company",
                  picks: [
                    address("billing-and-accounts@very-long-energy-company.example", "Sun", 8),
                    address("hello@wind.example", "Wind Energy", 2),
                  ],
                },
              ],
              words: ["invoice"],
            }),
          ],
          note: null,
        }),
      );
    }
    return route.fulfill(json({ places: [], note: "exception" }));
  });
  return calls;
}

async function typeCheckSave(page: Page): Promise<void> {
  const calls = installMocks(page);
  await loginWithSmokeCredentials(page);
  await page.goto("/settings/email#labels");

  await page
    .getByLabel("What should go where?")
    .fill(
      "Everything from the school goes into School. Bills from the energy company with invoice in the subject go to House. Delete everything old except invoices.",
    );
  await page.getByRole("button", { name: "Read it" }).click();

  const list = page.getByRole("list", { name: "To check" });
  await expect(list).toContainText("Everyone at greenhill-primary-school.example");
  await expect(list).toContainText("Which of these do you mean?");
  await expect(page.getByText("Lumogis couldn't turn this into a rule:")).toBeVisible();
  await expectNoPageHorizontalOverflow(page);
  await list.getByRole("checkbox", { name: /Wind Energy/ }).click();
  expect(calls.filter((c) => c.path === "save")).toHaveLength(0);

  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("Saved 2 labels and 2 rules.")).toBeVisible();
  expect(calls.find((c) => c.path === "save")?.body.rules).toEqual([
    { slug: "school", match: { sender_domain: ["greenhill-primary-school.example"] } },
    { slug: "house", match: { sender: ["hello@wind.example"], subject_contains: ["invoice"] } },
  ]);
}

async function acceptSuggestion(page: Page): Promise<void> {
  const calls = installMocks(page);
  await loginWithSmokeCredentials(page);
  await page.goto("/settings/email#labels");

  await expect(
    page.getByText("Health. 12 mails, for example from Dr Weber and Dental Care."),
  ).toBeVisible();
  await page.getByRole("button", { name: "Add label: Health" }).click();
  await expect(page.getByLabel("The AI at home goes by this:")).toHaveValue(
    "doctors, dentists and pharmacies",
  );
  await expectNoPageHorizontalOverflow(page);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("Saved 1 label.")).toBeVisible();
  expect(calls.find((c) => c.path === "save")?.body.categories).toEqual([
    { slug: "health", label: "Health", parent: "admin", hint: "doctors, dentists and pharmacies" },
  ]);
  expect(calls.find((c) => c.path === "turn-down")?.body).toEqual({ key: "health" });
}

test.describe("own words for email labels (LUM-1145)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("type, check, save", async ({ page }) => {
    await typeCheckSave(page);
  });

  test("accept a suggested label", async ({ page }) => {
    await acceptSuggestion(page);
  });
});

test.describe("own words for email labels on a phone (LUM-1145)", () => {
  test.use({ viewport: { width: 360, height: 780 } });

  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("type, check, save", async ({ page }) => {
    await typeCheckSave(page);
  });

  test("accept a suggested label", async ({ page }) => {
    await acceptSuggestion(page);
  });
});
