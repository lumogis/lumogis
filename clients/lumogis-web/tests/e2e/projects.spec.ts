// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1040 — projects, in the browser: create a project, write its instructions, start a chat in
// it, see the project's label on the chat, open the Library picker from the chat's Add sheet,
// then delete the project and land on a new chat. Desktop (1440) and phone (390).
//
// What this spec does NOT assert, on purpose (vacuous-test principle): which past-chat summaries
// an answer used. The memory boundary is computed on the server; its proof is
// `orchestrator/tests/integration/test_projects_live.py` (live Qdrant, both directions) and
// `orchestrator/tests/test_projects_service.py`. A browser test cannot see it.
//
// Not covered here, and why: moving a saved chat out of a project and "Show more" need a saved
// chat, which needs a model to answer; the Vitest suite (`tests/features/projects`) covers the
// move dialog and the page against scripted responses.
//
// Harness contract: the Lumogis stack must be running and smoke credentials set (see
// `smoke-auth.ts`); without them every test here is skipped.

import { expect, test, type Page } from "@playwright/test";

import {
  dismissOnboardingIfPresent,
  hasSmokeCreds,
  loginWithSmokeCredentials,
  smokeCredsSkipMessage,
} from "./smoke-auth";
import { expectNoPageHorizontalOverflow } from "./layout";

const NAME = `E2E project ${Date.now()}`;

async function openChatList(page: Page, phone: boolean) {
  if (phone) {
    await page.getByRole("button", { name: "Chats" }).click();
    return page.getByRole("dialog", { name: "Chats" });
  }
  return page.getByRole("navigation", { name: "Primary navigation" }).getByTestId("sidebar-chats");
}

async function flow(page: Page, phone: boolean): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto("/chat");
  await dismissOnboardingIfPresent(page);

  // Create a project from the chat list's Projects block; it opens on its own page.
  let list = await openChatList(page, phone);
  await list.getByRole("button", { name: "New project" }).click();
  await page.getByLabel("Project name").fill(NAME);
  await page.getByRole("button", { name: "Create project" }).click();
  await expect(page).toHaveURL(/\/chat\/projects\/[0-9a-f-]{36}$/);
  await expect(page.getByLabel("Project name")).toHaveValue(NAME);

  // The page is not a chat: no composer, no chat top bar.
  await expect(page.getByLabel(/^message$/i)).toHaveCount(0);

  // Instructions save and survive a reload.
  await page.getByRole("textbox", { name: "Instructions" }).fill("Budget is EUR 15,000");
  await page.getByRole("button", { name: "Save instructions" }).click();
  await page.reload();
  await expect(page.getByRole("textbox", { name: "Instructions" })).toHaveValue("Budget is EUR 15,000");

  // The Library picker searches by name and says so when nothing matches.
  await page.getByRole("button", { name: "Add from your Library" }).click();
  const picker = page.getByTestId("library-picker");
  await picker.getByLabel("Search your Library").fill("zzz-no-such-document-zzz");
  await expect(picker.getByText("No Library documents match")).toBeVisible();
  await page.keyboard.press("Escape");

  // New chat in this project lands on a NEW chat, labelled with the project.
  await page.getByRole("button", { name: "New chat in this project" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await expect(page.getByTestId("chat-home")).toBeVisible();
  await expect(page.getByTestId("chat-project-label")).toContainText(NAME);

  // "From your Library" is in the chat's Add sheet too.
  // VERIFY-PLAN: updated to match implementation (the composer's Add button is "Attach a file or photo").
  await page.getByRole("button", { name: "Attach a file or photo" }).click();
  await expect(page.getByRole("menuitem", { name: "From your Library" }).or(page.getByRole("button", { name: "From your Library" }))).toBeVisible();
  await page.keyboard.press("Escape");

  // The project is in the chat list; opening it comes back to the page. Delete it.
  list = await openChatList(page, phone);
  await list.getByRole("button", { name: new RegExp(NAME) }).click();
  await expect(page).toHaveURL(/\/chat\/projects\/[0-9a-f-]{36}$/);
  await page.getByRole("button", { name: "Delete project" }).click();
  await expect(page.getByText("Its chats and files stay.")).toBeVisible();
  await page.getByRole("button", { name: "Delete project" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await expectNoPageHorizontalOverflow(page);
}

test.describe("Projects", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("desktop (1440x900)", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await flow(page, false);
  });

  test("phone (390x844)", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await flow(page, true);
  });
});
