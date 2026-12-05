// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-886 — live two-member proof that signing out hands the next member a clean device.
//
// Why a real browser: jsdom + fake-indexeddb only approximate the ordering between a
// page's unmount-time IndexedDB draft write and the sign-out wipe (D8), and the
// cross-tab `storage` event (D13). The Vitest suites (`tests/auth/`) prove the logic;
// this proves the engine behaviour.
//
// LUM-994: chats are saved on the server and shown through the query cache, so a transcript
// is never written to `sessionStorage` any more. This spec also proves that no
// `lumogis-chat-threads` key is ever written (the key stays in the sign-out wipe for one
// release, for tabs that were open across the update). That the in-memory id of the open
// chat is forgotten on sign-out is proven in Vitest (tests/auth/clientStateBoundary.test.ts):
// a full page load, which this spec uses to move between pages, would clear it anyway.
//
// Requires a running stack (`make web-e2e-prove`) with admin (LUMOGIS_WEB_SMOKE_*) and
// member (DEMO_MEMBER_*) credentials. Run with E2E_REQUIRE_CREDS=1 so a missing
// credential fails instead of skipping. No route mocks.

import { test, expect, type Page } from "@playwright/test";

import { adminCreds, hasTwoUserCreds, loginAs, memberCreds, twoUserCredsSkipMessage } from "./two-user-auth";

const THREADS_KEY = "lumogis-chat-threads";
const MARKER_KEY = "lumogis:last-signed-in-user";

async function signOut(page: Page): Promise<void> {
  // Wide screen: the account menu in the sidebar. Phone (390 px): the "More" tab opens a sheet
  // that holds "Sign out" (see shell_nav.spec.ts); a plain member has no More tab, because
  // Settings is the fifth tab, and signs out at the end of /settings instead (SettingsHome).
  // LUM-1011: the only divergence between the two runs.
  const account = page.getByRole("button", { name: "Account menu" });
  const more = page.getByRole("navigation", { name: "Primary navigation" }).getByRole("button", { name: /^More/ });
  if (await account.isVisible().catch(() => false)) {
    await account.click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
  } else if (await more.isVisible().catch(() => false)) {
    await more.click();
    await page.getByRole("dialog", { name: "More" }).getByRole("button", { name: "Sign out" }).click();
  } else {
    await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Settings" }).click();
    await page.getByRole("button", { name: "Sign out" }).click();
  }
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible({ timeout: 15_000 });
}

/** Every key of idb-keyval's default store (`keyval-store`/`keyval`), as strings. */
async function idbKeys(page: Page): Promise<string[]> {
  return page.evaluate(
    () =>
      new Promise<string[]>((resolve, reject) => {
        const open = indexedDB.open("keyval-store");
        open.onerror = () => reject(open.error);
        open.onsuccess = () => {
          const db = open.result;
          if (!db.objectStoreNames.contains("keyval")) {
            db.close();
            resolve([]);
            return;
          }
          const req = db.transaction("keyval", "readonly").objectStore("keyval").getAllKeys();
          req.onerror = () => reject(req.error);
          req.onsuccess = () => {
            db.close();
            resolve(req.result.filter((k): k is string => typeof k === "string"));
          };
        };
      }),
  );
}

async function threadsKey(page: Page): Promise<string | null> {
  return page.evaluate((key) => sessionStorage.getItem(key), THREADS_KEY);
}

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

for (const vp of VIEWPORTS) {
  test.describe(`LUM-886 sign-out client state (live, ${vp.label})`, () => {
    // LUM-1011: one serial order per viewport, each with its own data.
    test.describe.configure({ mode: "serial", timeout: 240_000 });
    test.use({ viewport: vp.size });
    test.skip(!hasTwoUserCreds, twoUserCredsSkipMessage);

    test("54 signing out hands the next member a clean device", async ({ page, context }) => {
      let storedOutboxRow = false;
      try {
        await loginAs(page, adminCreds.email, adminCreds.password);
        await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
        const markerA = await page.evaluate((k) => localStorage.getItem(k), MARKER_KEY);
        expect(markerA).toBeTruthy();
        // LUM-994: nothing writes the old thread key any more, not even on the chat page.
        expect(await threadsKey(page)).toBeNull();

        // A quick-capture draft and an unsynced offline capture (the only copy — must survive).
        await page.goto("/capture");
        const note = page.getByPlaceholder(/short note/i);
        await note.fill("admin offline capture");
        await context.setOffline(true);
        await page.waitForFunction(() => navigator.onLine === false);
        await page.getByTestId("quick-capture-save-local").click();
        storedOutboxRow = true;
        await context.setOffline(false);
        await page.waitForFunction(() => navigator.onLine === true);
        await note.fill("admin quick-capture draft");

        // Type in the chat composer and sign out inside the 400 ms debounce, so the only draft
        // write is ChatPage's unmount write racing the wipe (D8 in a real browser).
        await page.goto("/chat");
        await expect(page.getByTestId("chat-page")).toBeVisible();
        await page.getByLabel("Message", { exact: true }).fill("admin half-typed secret");
        await signOut(page);

        // --- on the login form, before the next sign-in
        expect(await threadsKey(page)).toBeNull();
        const keys = await idbKeys(page);
        expect(keys.filter((k) => k.startsWith("lumogis:draft:"))).toEqual([]);
        expect(keys.some((k) => k.startsWith("lumogis:capture-outbox:"))).toBe(true);

        // --- the member signs in
        await loginAs(page, memberCreds.email, memberCreds.password);
        await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
        await expect(page.getByLabel("Message", { exact: true })).toHaveValue("");
        // The member lands on a new chat, not in whatever chat the admin had open, and no thread key exists.
        await expect(page).toHaveURL(/\/chat$/);
        expect(await threadsKey(page)).toBeNull();
        const markerB = await page.evaluate((k) => localStorage.getItem(k), MARKER_KEY);
        expect(markerB).toBeTruthy();
        expect(markerB).not.toBe(markerA);

        await page.goto("/capture");
        await expect(page.getByPlaceholder(/short note/i)).toHaveValue("");
        await page.getByTestId("capture-tab-outbox").click();
        await expect(page.getByTestId("capture-outbox-stats")).toContainText(/Pending:\s*0/);
        await expect(page.getByTestId("capture-outbox-list")).toHaveCount(0);
        await signOut(page);

        // --- the admin signs back in and still has the capture
        await loginAs(page, adminCreds.email, adminCreds.password);
        await page.goto("/capture");
        await page.getByTestId("capture-tab-outbox").click();
        const list = page.getByTestId("capture-outbox-list");
        await expect(list.locator("li")).toHaveCount(1);
      } finally {
        // Leave no row behind, even when the body failed midway (R1-D6.5).
        if (storedOutboxRow) {
          try {
            if (!(await page.getByTestId("chat-page").isVisible().catch(() => false))) {
              await loginAs(page, adminCreds.email, adminCreds.password);
            }
            await page.goto("/capture");
            await page.getByTestId("capture-tab-outbox").click();
            const discard = page.getByTestId("capture-outbox-list").getByRole("button", { name: "Discard" });
            while ((await discard.count()) > 0) {
              await discard.first().click();
              await page.waitForTimeout(150);
            }
          } catch {
            /* best effort cleanup */
          }
        }
      }
    });

    test("54a a second tab is signed out when the member signs out in the first", async ({ browser }) => {
      const context = await browser.newContext({ viewport: vp.size });
      try {
        const page1 = await context.newPage();
        await loginAs(page1, adminCreds.email, adminCreds.password);
        const page2 = await context.newPage();
        await page2.goto("/chat");
        await expect(page2.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });

        await signOut(page1);

        // No reload and no request: the `storage` event signs the other tab out.
        await expect(page2.getByRole("heading", { name: "Sign in" })).toBeVisible({ timeout: 2_000 });
      } finally {
        await context.close();
      }
    });
  });
}
