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

/** Write one value into idb-keyval's default store, as the app's own drafts do. */
async function idbPut(page: Page, key: string, value: string): Promise<void> {
  await page.evaluate(
    ([k, v]) =>
      new Promise<void>((resolve, reject) => {
        const open = indexedDB.open("keyval-store");
        open.onerror = () => reject(open.error);
        open.onupgradeneeded = () => {
          if (!open.result.objectStoreNames.contains("keyval")) open.result.createObjectStore("keyval");
        };
        open.onsuccess = () => {
          const db = open.result;
          const tx = db.transaction("keyval", "readwrite");
          tx.objectStore("keyval").put(v, k);
          tx.oncomplete = () => {
            db.close();
            resolve();
          };
          tx.onerror = () => reject(tx.error);
        };
      }),
    [key, value] as const,
  );
}

/** Remove every key under these prefixes (test cleanup; the notes page has no bulk discard). */
async function idbDeleteByPrefix(page: Page, prefixes: string[]): Promise<void> {
  await page.evaluate(
    (ps) =>
      new Promise<void>((resolve, reject) => {
        const open = indexedDB.open("keyval-store");
        open.onerror = () => reject(open.error);
        open.onsuccess = () => {
          const db = open.result;
          if (!db.objectStoreNames.contains("keyval")) {
            db.close();
            resolve();
            return;
          }
          const tx = db.transaction("keyval", "readwrite");
          const store = tx.objectStore("keyval");
          const req = store.getAllKeys();
          req.onsuccess = () => {
            for (const k of req.result) if (typeof k === "string" && ps.some((p) => k.startsWith(p))) store.delete(k);
          };
          tx.oncomplete = () => {
            db.close();
            resolve();
          };
          tx.onerror = () => reject(tx.error);
        };
      }),
    prefixes,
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

        // An unsynced offline note (the only copy: it must survive) and a capture draft key (capture
        // no longer writes drafts, but the key family is still wiped at sign-out). Uploads are
        // refused at the network so the note stays on the device when the connection returns.
        await page.route("**/api/v1/captures", (route) =>
          route.request().method() === "POST" ? route.abort("failed") : route.continue(),
        );
        await page.goto("/capture");
        await expect(page.getByTestId("capture-page")).toBeVisible({ timeout: 30_000 });
        await context.setOffline(true);
        await page.waitForFunction(() => navigator.onLine === false);
        await page.getByRole("button", { name: "New note" }).click();
        await page.getByLabel("Note", { exact: true }).fill("admin offline capture");
        await expect(page).toHaveURL(/\/capture\/device\//);
        await page.getByRole("button", { name: "Back" }).click();
        await expect(page.getByRole("button", { name: /admin offline capture, not synced/i })).toBeVisible();
        storedOutboxRow = true;
        await context.setOffline(false);
        await page.waitForFunction(() => navigator.onLine === true);
        await idbPut(page, "lumogis:draft:capture:e2e-draft", "admin quick-capture draft");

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
        expect(keys.some((k) => k.startsWith("lumogis:capture-notes:"))).toBe(true);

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

        // The other member's notes page shows none of the admin's waiting notes.
        await page.goto("/capture");
        await expect(page.getByTestId("capture-page")).toBeVisible({ timeout: 30_000 });
        await expect(page.getByText("Not synced")).toHaveCount(0);
        await expect(page.getByText("admin offline capture")).toHaveCount(0);
        await signOut(page);

        // --- the admin signs back in and still has the note
        // Flaked once at 390 px in a combined run (2026-12-08: the card had no "not synced" mark),
        // then passed 4/4 isolated. Verification found the product's owner fences hold: an upload
        // for the admin cannot start while the member is signed in. The fence above aborts only
        // the create POST, so if this fails again, check first whether the note reached the server
        // by another request before suspecting the sign-out path.
        await loginAs(page, adminCreds.email, adminCreds.password);
        await page.goto("/capture");
        await expect(page.getByRole("button", { name: /admin offline capture, not synced/i })).toBeVisible({
          timeout: 30_000,
        });
      } finally {
        // Leave no row behind, even when the body failed midway (R1-D6.5): remove the device
        // note's keys and the draft key directly.
        if (storedOutboxRow) {
          try {
            if (!(await page.getByTestId("chat-page").isVisible().catch(() => false))) {
              await loginAs(page, adminCreds.email, adminCreds.password);
            }
            await idbDeleteByPrefix(page, ["lumogis:capture-notes:", "lumogis:draft:capture:"]);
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
