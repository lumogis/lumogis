// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-933 (from LUM-936) — live proof that signing out ends notifications in that browser, online
// and offline. Two browsers of one member have notifications on; one of them signs out.
//
// Real: Lumogis Web with its service worker, Caddy, Core, the database, Core's push sending.
// Imitated: the browser's PushManager (a headless Chromium has no push service behind it) and that
// service itself (tests/compose/fake_push_service.py). The imitated browser notes the address it
// gave up, the test passes that on to the service, and the service then answers 410 for it, as
// RFC 8030 asks. So this proves neither delivery to a real device nor that a real service answers so.
//
// Needs the fresh web-e2e stack (.github/scripts/web-e2e-stack.sh): web push keys, the invented
// push service and WEBPUSH_DEV_ECHO=true. No route mocks.

import { test, expect, type APIRequestContext, type Browser, type Page } from "@playwright/test";

import { adminCreds, hasTwoUserCreds, loginAs, memberCreds, signOut, twoUserCredsSkipMessage } from "./two-user-auth";

/** The push service as this test reaches it, and as Core reaches it inside the stack. */
const PUSH_URL = process.env.LUMOGIS_E2E_PUSH_URL ?? "";
const PUSH_URL_FOR_CORE = "http://push-service:9000";
const STUB_KEY = "e2e-push-subscription";
const GIVEN_UP_KEY = "e2e-push-given-up";

/** Runs in the page before the app: a PushManager that keeps its subscription in localStorage. */
function imitatePushManager(o: { base: string; name: string; key: string; givenUpKey: string }): void {
  const { base, name, key, givenUpKey } = o;
  const encode = (bytes: ArrayBuffer): string =>
    btoa(String.fromCharCode(...new Uint8Array(bytes)))
      .replace(/\+/g, "-")
      .replace(/\//g, "_")
      .replace(/=+$/, "");
  const current = () => {
    const stored = localStorage.getItem(key);
    if (!stored) return null;
    return {
      toJSON: () => JSON.parse(stored) as unknown,
      unsubscribe: async () => {
        localStorage.removeItem(key);
        localStorage.setItem(givenUpKey, stored);
        return true;
      },
    };
  };
  const manager = {
    getSubscription: async () => current(),
    subscribe: async () => {
      if (!localStorage.getItem(key)) {
        const pair = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
        const p256dh = encode(await crypto.subtle.exportKey("raw", pair.publicKey));
        const auth = encode(crypto.getRandomValues(new Uint8Array(16)).buffer);
        const endpoint = `${base}/${name}-${crypto.randomUUID()}`;
        localStorage.setItem(key, JSON.stringify({ endpoint, keys: { p256dh, auth } }));
      }
      return current();
    },
  };
  Object.defineProperty(ServiceWorkerRegistration.prototype, "pushManager", { get: () => manager });
  Object.defineProperty(Notification, "permission", { get: () => "granted" });
  Notification.requestPermission = async () => "granted";
}

async function openBrowser(browser: Browser, name: string): Promise<Page> {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await context.addInitScript(imitatePushManager, {
    base: PUSH_URL_FOR_CORE,
    name,
    key: STUB_KEY,
    givenUpKey: GIVEN_UP_KEY,
  });
  return context.newPage();
}

/** The push address this browser holds now (or the last one it gave up), or null. */
async function browserAddress(page: Page, key = STUB_KEY): Promise<string | null> {
  const stored = await page.evaluate((k) => localStorage.getItem(k), key);
  return stored ? (JSON.parse(stored) as { endpoint: string }).endpoint.replace(`${PUSH_URL_FOR_CORE}/`, "") : null;
}

async function turnOnPush(page: Page): Promise<string> {
  await page.goto("/settings/notifications");
  await page.getByRole("button", { name: "Enable browser push on this device" }).click();
  await expect(page.getByText("This browser is registered for Web Push.")).toBeVisible({ timeout: 30_000 });
  const address = await browserAddress(page);
  expect(address).toBeTruthy();
  return address!;
}

/** The member signed in here has no browser with notifications, and this browser holds no address. */
async function expectNoPushHere(page: Page): Promise<void> {
  await page.goto("/settings/notifications");
  await expect(page.getByText("No browser is signed up for notifications yet.")).toBeVisible({ timeout: 30_000 });
  expect(await browserAddress(page)).toBeNull();
}

/** The member's own view of the server, through the API with a session of its own. */
class MemberApi {
  private constructor(
    private readonly request: APIRequestContext,
    private readonly headers: Record<string, string>,
  ) {}

  static async signIn(request: APIRequestContext, origin: string): Promise<MemberApi> {
    const login = await request.post("/api/v1/auth/login", {
      data: { email: memberCreds.email, password: memberCreds.password },
      headers: { Origin: origin },
    });
    expect(login.status()).toBe(200);
    const { access_token: token } = (await login.json()) as { access_token: string };
    return new MemberApi(request, { Authorization: `Bearer ${token}` });
  }

  async rowIds(): Promise<number[]> {
    const res = await this.request.get("/api/v1/notifications/subscriptions", { headers: this.headers });
    expect(res.status()).toBe(200);
    return ((await res.json()) as { subscriptions: { id: number }[] }).subscriptions.map((s) => s.id);
  }

  async removeAllRows(): Promise<void> {
    for (const id of await this.rowIds()) {
      await this.request.delete(`/api/v1/notifications/subscriptions/${id}`, { headers: this.headers });
    }
  }

  /** Send the member a notification: what Core reports, and what reached the push service. */
  async notify(): Promise<{ sent: number; pruned: number; failed: number; delivered: string[]; refused: string[] }> {
    const before = (await this.received()).length;
    const res = await this.request.get("/api/v1/notifications/test", { headers: this.headers });
    expect(res.status()).toBe(200);
    const { sent, pruned, failed } = (await res.json()) as { sent: number; pruned: number; failed: number };
    const posts = (await this.received()).slice(before);
    const at = (status: number) => posts.filter((p) => p.status === status).map((p) => p.address).sort();
    return { sent, pruned, failed, delivered: at(201), refused: at(410) };
  }

  private async received(): Promise<{ address: string; status: number }[]> {
    return (await (await this.request.get(PUSH_URL)).json()) as { address: string; status: number }[];
  }
}

test.describe("LUM-933 notifications and sign-out (live)", () => {
  test.describe.configure({ mode: "serial", timeout: 240_000 });
  test.skip(!hasTwoUserCreds, twoUserCredsSkipMessage);
  test.skip(!PUSH_URL, "Set LUMOGIS_E2E_PUSH_URL: needs the web-e2e stack with its invented push service.");

  let api: MemberApi;
  let pageA: Page;
  let pageB: Page;
  let addressA: string;
  let addressB: string;
  let rowA: number;
  let rowB: number;

  test.beforeEach(async ({ browser, request, baseURL }) => {
    api = await MemberApi.signIn(request, baseURL ?? "");
    await api.removeAllRows();
    pageA = await openBrowser(browser, "a");
    pageB = await openBrowser(browser, "b");
    await loginAs(pageA, memberCreds.email, memberCreds.password);
    addressA = await turnOnPush(pageA);
    [rowA] = await api.rowIds();
    await loginAs(pageB, memberCreds.email, memberCreds.password);
    addressB = await turnOnPush(pageB);
    rowB = (await api.rowIds()).find((id) => id !== rowA)!;
    expect(await api.notify()).toEqual({
      sent: 2,
      pruned: 0,
      failed: 0,
      delivered: [addressA, addressB].sort(),
      refused: [],
    });
  });

  test.afterEach(async () => {
    await pageA?.context().close();
    await pageB?.context().close();
    await api?.removeAllRows();
  });

  const onlyB = () => ({ sent: 1, pruned: 0, failed: 0, delivered: [addressB], refused: [] });

  test("signing out online ends notifications here until the same member returns", async () => {
    await signOut(pageA);
    // Checked on the sign-in page: the browser gave up its address and the server row is gone,
    // so Core does not even try it.
    expect(await browserAddress(pageA)).toBeNull();
    expect(await api.rowIds()).toEqual([rowB]);
    expect(await api.notify()).toEqual(onlyB());

    // Another member does not inherit the choice this browser kept for the first one.
    await loginAs(pageA, adminCreds.email, adminCreds.password);
    await expectNoPushHere(pageA);
    expect(await api.notify()).toEqual(onlyB());
    await signOut(pageA);

    await loginAs(pageA, memberCreds.email, memberCreds.password);
    await expect.poll(async () => (await api.rowIds()).length, { timeout: 30_000 }).toBe(2);
    const newAddressA = await browserAddress(pageA);
    expect(newAddressA).not.toBe(addressA);
    expect((await api.notify()).delivered).toEqual([newAddressA, addressB].sort());
  });

  test("signing out offline ends notifications here, also when another member signs in", async ({ request }) => {
    await pageA.context().setOffline(true);
    await signOut(pageA);
    expect(await browserAddress(pageA)).toBeNull();
    // The server could not be told, so its row waits. The push service knows the address is gone.
    expect(await api.rowIds()).toEqual([rowA, rowB]);
    const givenUp = await browserAddress(pageA, GIVEN_UP_KEY);
    expect(givenUp).toBe(addressA);
    expect((await request.delete(`${PUSH_URL}/${givenUp}`)).status()).toBe(204);

    await pageA.context().setOffline(false);
    await loginAs(pageA, adminCreds.email, adminCreds.password);
    await expectNoPushHere(pageA);
    // The next notification is refused for A, and Core drops the row for good.
    expect(await api.notify()).toEqual({
      sent: 1,
      pruned: 1,
      failed: 0,
      delivered: [addressB],
      refused: [addressA],
    });
    expect(await api.rowIds()).toEqual([rowB]);
    expect(await api.notify()).toEqual(onlyB());
  });
});
