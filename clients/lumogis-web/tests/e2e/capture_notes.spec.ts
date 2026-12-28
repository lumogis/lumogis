// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-977 step 2b — the notes page and quick editor against a mocked capture API (PM1–PM9), at
// 1280 px and at 390 px with touch. Client behaviour only: nothing here asserts what the server
// computes (what chat recalls is proven by the server's live tests and capture-notes-live.spec.ts),
// so a route mock is the right tool. The mock keeps its own notes, so a save followed by a reload
// of the list behaves like the server.
//
// Signs in as the smoke user (the way phone_layout.spec.ts does), so it runs with the other
// smoke-user specs in one worker.

import { expect, test, type Page, type Route } from "@playwright/test";

import { expectNoPageHorizontalOverflow } from "./layout";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

interface MockNote {
  id: string;
  client_id: string | null;
  title: string | null;
  text: string | null;
  url: string | null;
  in_chat: boolean;
  pinned: boolean;
  recall_state: "current" | "catching_up";
  /** Server-computed in real life; a test sets it to move the note along. */
  learn_status?: "never" | "learning" | "learned" | "changed" | "failed";
  updated_at: string;
}

interface Seen {
  method: string;
  path: string;
  body: Record<string, unknown> | null;
}

class CaptureMock {
  notes: MockNote[] = [];
  seen: Seen[] = [];
  older = 0;
  /** While set, every capture request is aborted as if the network were down. */
  serverDown = false;
  /** The next N PATCH answers are 503. */
  patchFailures = 0;
  /** The next DELETE answers 503 with the refusal code. */
  deleteRefused = false;
  private counter = 0;

  seed(over: Partial<MockNote> & { text: string }): MockNote {
    this.counter += 1;
    const n: MockNote = {
      id: `cap-mock-${this.counter}`,
      client_id: null,
      title: null,
      url: null,
      in_chat: true,
      pinned: false,
      recall_state: "current",
      updated_at: new Date(Date.now() - this.counter * 1000).toISOString(),
      ...over,
    };
    this.notes.push(n);
    return n;
  }

  of(method: string, re: RegExp): Seen[] {
    return this.seen.filter((s) => s.method === method && re.test(s.path));
  }

  private detail(n: MockNote): Record<string, unknown> {
    return {
      id: n.id,
      capture_type: "text",
      title: n.title,
      text: n.text,
      url: n.url,
      tags: null,
      status: "indexed",
      in_chat: n.in_chat,
      pinned: n.pinned,
      recall_state: n.recall_state,
      learn_status: n.learn_status ?? "never",
      learned_at: n.learn_status === "learned" ? n.updated_at : null,
      source_channel: "lumogis_web",
      attachments: [],
      transcripts: [],
      created_at: n.updated_at,
      updated_at: n.updated_at,
    };
  }

  async handle(route: Route): Promise<void> {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const method = req.method();
    if (this.serverDown) return route.abort("internetdisconnected");
    const body = ((): Record<string, unknown> | null => {
      try {
        return req.postDataJSON() as Record<string, unknown> | null;
      } catch {
        return null;
      }
    })();
    this.seen.push({ method, path, body });
    const json = (status: number, payload: unknown): Promise<void> =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(payload) });

    if (path === "/api/v1/captures/older-notes") {
      if (method === "POST") {
        const n = this.older;
        this.older = 0;
        return json(200, { count: n });
      }
      return json(200, { count: this.older });
    }
    if (path === "/api/v1/captures") {
      if (method === "GET") {
        // A plain substring stand-in: what the server matches and how it orders is its own tests' job.
        const q = url.searchParams.get("q")?.toLowerCase() ?? "";
        const list = this.notes
          .filter((n) => !q || `${n.title ?? ""} ${n.text ?? ""}`.toLowerCase().includes(q))
          .sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updated_at.localeCompare(a.updated_at));
        const limit = Number(url.searchParams.get("limit") ?? 30);
        const offset = Number(url.searchParams.get("offset") ?? 0);
        return json(200, {
          captures: list.slice(offset, offset + limit).map((n) => ({
            id: n.id,
            capture_type: "text",
            title: n.title,
            text: n.text,
            url: n.url,
            status: "indexed",
            in_chat: n.in_chat,
            pinned: n.pinned,
            recall_state: n.recall_state,
            learned: n.learn_status === "learned" || n.learn_status === "changed",
            attachment_count: 0,
            transcript_count: 0,
            created_at: n.updated_at,
            updated_at: n.updated_at,
          })),
          total: list.length,
          limit,
          offset,
        });
      }
      if (method === "POST") {
        const clientId = String(body?.client_id ?? "");
        const existing = this.notes.find((n) => n.client_id === clientId);
        if (existing) return json(200, { capture_id: existing.id, status: "pending" });
        const n = this.seed({ text: "", client_id: clientId });
        n.text = null;
        n.updated_at = new Date().toISOString();
        return json(201, { capture_id: n.id, status: "pending" });
      }
    }
    const learn = /^\/api\/v1\/captures\/([^/]+)\/learn$/.exec(path);
    if (learn && method === "POST") {
      const n = this.notes.find((x) => x.id === decodeURIComponent(learn[1]!));
      if (!n) return json(404, { detail: { error: "capture_not_found" } });
      n.learn_status = "learning";
      return json(202, { status: "queued" });
    }
    const m = /^\/api\/v1\/captures\/([^/]+)$/.exec(path);
    if (m) {
      const n = this.notes.find((x) => x.id === decodeURIComponent(m[1]!));
      if (!n) return json(404, { detail: { error: "capture_not_found" } });
      if (method === "GET") return json(200, this.detail(n));
      if (method === "PATCH") {
        if (this.patchFailures > 0) {
          this.patchFailures -= 1;
          return json(503, { detail: { error: "recall_update_unavailable" } });
        }
        for (const k of ["title", "text", "url", "in_chat", "pinned"] as const) {
          if (body && k in body) (n as unknown as Record<string, unknown>)[k] = body[k];
        }
        n.updated_at = new Date().toISOString();
        return json(200, this.detail(n));
      }
      if (method === "DELETE") {
        if (this.deleteRefused) {
          this.deleteRefused = false;
          return json(503, { detail: { error: "note_delete_unavailable" } });
        }
        this.notes = this.notes.filter((x) => x !== n);
        return route.fulfill({ status: 204 });
      }
    }
    return json(404, { detail: "unexpected in capture_notes.spec" });
  }
}

async function install(page: Page): Promise<CaptureMock> {
  const mock = new CaptureMock();
  await page.route(/\/api\/v1\/captures(\/.*)?(\?.*)?$/, (route) => mock.handle(route));
  return mock;
}

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 }, touch: false },
  { label: "390", size: { width: 390, height: 844 }, touch: true },
] as const;

for (const vp of VIEWPORTS) {
  test.describe(`notes page and quick editor, mocked API (${vp.label})`, () => {
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
    test.use({ viewport: vp.size, hasTouch: vp.touch });
    test.setTimeout(60_000);

    let mock: CaptureMock;
    test.beforeEach(async ({ page }) => {
      mock = await install(page);
    });

    const open = async (page: Page, path = "/capture"): Promise<void> => {
      await loginWithSmokeCredentials(page);
      await page.goto(path);
    };

    test("PM1 the grid shows the notes' words and marks; the older-notes banner answers and goes", async ({ page }) => {
      mock.seed({ title: "Shopping", text: "milk and eggs" });
      mock.seed({ text: "kept out of chat", in_chat: false });
      mock.seed({ text: "behind", recall_state: "catching_up" });
      mock.older = 2;
      await open(page);
      await expect(page.getByTestId("capture-page")).toBeVisible();
      await expect(page.getByRole("button", { name: /^Shopping/ })).toContainText("milk and eggs");
      await expect(page.getByRole("button", { name: /kept out of chat, not in chat/ })).toBeVisible();
      await expect(page.getByRole("button", { name: /behind, not in chat yet/ })).toBeVisible();
      const banner = page.getByTestId("older-notes-banner");
      await expect(banner).toContainText("2 older notes aren't in chat.");
      await banner.getByRole("button", { name: "Use them in chat" }).click();
      await expect(banner).toHaveCount(0);
      expect(mock.of("POST", /older-notes$/)[0]!.body).toEqual({ use_in_chat: true });
    });

    test("PM2 + opens a blank note that saves itself: POST {client_id}, then PATCH; no Save button", async ({ page }) => {
      await open(page);
      await page.getByRole("button", { name: "New note" }).click();
      const body = page.getByLabel("Note", { exact: true });
      await expect(body).toBeFocused();
      await body.fill("hello from the editor");
      await expect.poll(() => mock.of("PATCH", /\/captures\/cap-mock-/).length, { timeout: 15_000 }).toBeGreaterThan(0);
      const posts = mock.of("POST", /\/api\/v1\/captures$/);
      expect(posts).toHaveLength(1);
      expect(Object.keys(posts[0]!.body ?? {})).toEqual(["client_id"]);
      expect(mock.of("PATCH", /./)[0]!.body).toEqual({ text: "hello from the editor" });
      await expect(page.getByRole("button", { name: /^save/i })).toHaveCount(0);
      await page.getByRole("button", { name: "Back" }).click();
      await expect(page.getByTestId("capture-page")).toBeVisible();
      await expect(page.getByRole("button", { name: /hello from the editor/ })).toBeVisible();
    });

    test("PM3 offline: the note waits on the device (Not synced), then uploads by itself when the connection returns", async ({
      page,
      context,
    }) => {
      await open(page);
      await expect(page.getByTestId("capture-page")).toBeVisible();
      mock.serverDown = true;
      await context.setOffline(true);
      await page.waitForFunction(() => navigator.onLine === false);
      await page.getByRole("button", { name: "New note" }).click();
      await page.getByLabel("Note", { exact: true }).fill("written offline");
      await expect(page).toHaveURL(/\/capture\/device\//);
      await page.getByRole("button", { name: "Back" }).click();
      await expect(page.getByRole("button", { name: /written offline, not synced/ })).toBeVisible();
      expect(mock.seen.filter((s) => s.path.startsWith("/api/v1/captures") && s.method !== "GET")).toEqual([]);
      mock.serverDown = false;
      await context.setOffline(false);
      await page.waitForFunction(() => navigator.onLine === true);
      await expect
        .poll(() => mock.seen.filter((s) => s.method === "POST" && s.path === "/api/v1/captures").length, { timeout: 30_000 })
        .toBe(1);
      await expect.poll(() => mock.of("PATCH", /./).length, { timeout: 30_000 }).toBe(1);
      await expect(page.getByRole("button", { name: /written offline$/ })).toBeVisible({ timeout: 30_000 });
      await expect(page.getByText("Not synced")).toHaveCount(0);
    });

    test("PM4 Use in chat off sends {in_chat: false}", async ({ page }) => {
      mock.seed({ text: "to switch off" });
      await open(page);
      await page.getByRole("button", { name: /to switch off/ }).click();
      await page.getByRole("switch", { name: "Use in chat" }).click();
      await expect.poll(() => mock.of("PATCH", /./).length, { timeout: 15_000 }).toBe(1);
      expect(mock.of("PATCH", /./)[0]!.body).toEqual({ in_chat: false });
    });

    test("PM5 delete asks first and removes the card; a refused delete shows its copy and the note keeps saving", async ({
      page,
    }) => {
      mock.seed({ text: "delete me" });
      await open(page);
      await page.getByRole("button", { name: /delete me/ }).click();
      await page.getByRole("button", { name: "Note actions" }).click();
      await page.getByRole("menuitem", { name: /Delete note/ }).click();
      mock.deleteRefused = true;
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
      await expect(page.getByText(/Couldn't delete this note just now/)).toBeVisible();
      await page.getByLabel("Note", { exact: true }).fill("delete me, still here");
      await expect.poll(() => mock.of("PATCH", /./).length, { timeout: 15_000 }).toBe(1);
      await page.getByRole("button", { name: "Note actions" }).click();
      await page.getByRole("menuitem", { name: /Delete note/ }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
      await expect(page.getByTestId("capture-page")).toBeVisible();
      expect(mock.of("DELETE", /./)).toHaveLength(2);
      await expect(page.getByTestId("note-card")).toHaveCount(0);
    });

    test("PM6 a share is saved on a tap, opens a filled-in new note, is kept even if closed at once, and is never created twice", async ({ page }) => {
      await open(page, "/capture?title=Shared%20page&text=Worth%20reading&url=https%3A%2F%2Fexample.com%2Fp");
      await page.getByRole("button", { name: "Save note" }).click();
      await expect(page.getByLabel("Title", { exact: true })).toHaveValue("Shared page");
      await expect(page.getByLabel("Note", { exact: true })).toHaveValue("Worth reading\nhttps://example.com/p");
      await page.getByRole("button", { name: "Back" }).click();
      await expect(page.getByTestId("capture-page")).toBeVisible();
      await expect.poll(() => mock.of("POST", /\/api\/v1\/captures$/).length, { timeout: 15_000 }).toBe(1);
      await page.goBack();
      await page.waitForTimeout(1500);
      expect(mock.of("POST", /\/api\/v1\/captures$/)).toHaveLength(1);
    });

    test("PM8 a failing server leaves the editor editable and the card Not synced; the note uploads on the next trigger", async ({
      page,
    }) => {
      test.setTimeout(170_000);
      mock.patchFailures = 2;
      await open(page);
      await page.getByRole("button", { name: "New note" }).click();
      const body = page.getByLabel("Note", { exact: true });
      await body.fill("through a bad patch");
      await expect.poll(() => mock.of("PATCH", /./).length, { timeout: 15_000 }).toBeGreaterThanOrEqual(1);
      await expect(body).toBeEditable();
      await page.getByRole("button", { name: "Back" }).click();
      await expect(page.getByRole("button", { name: /through a bad patch, not synced/ })).toBeVisible();
      // The row backs off (30 s, then 60 s) and the 60 s timer sends it once the time has passed.
      await expect(page.getByRole("button", { name: /through a bad patch(?!, not synced)/ })).toBeVisible({ timeout: 140_000 });
      expect(mock.notes.find((n) => n.text === "through a bad patch")).toBeTruthy();
    });

    test("PM9 typing after a save is saved too: the last PATCH holds only the text, with both parts", async ({ page }) => {
      await open(page);
      await page.getByRole("button", { name: "New note" }).click();
      const body = page.getByLabel("Note", { exact: true });
      await body.fill("first part");
      await expect(page.getByTestId("note-status")).toHaveText("Saved", { timeout: 15_000 });
      await body.pressSequentially(" and the second part");
      await expect.poll(() => mock.of("PATCH", /./).length, { timeout: 15_000 }).toBe(2);
      await expect(page.getByTestId("note-status")).toHaveText("Saved", { timeout: 15_000 });
      const last = mock.of("PATCH", /./).at(-1)!;
      expect(Object.keys(last.body ?? {})).toEqual(["text"]);
      expect(mock.notes.at(-1)!.text).toBe("first part and the second part");
    });

    test("PL1 Learn from this note: Learning…, then Learned in the editor and on the card", async ({ page }) => {
      const note = mock.seed({ text: "Met Ada at Acme" });
      await open(page);
      await page.getByRole("button", { name: /^Met Ada at Acme/ }).click();
      await page.getByRole("button", { name: "Learn from this note" }).click();
      await expect(page.getByRole("button", { name: "Learning…" })).toBeDisabled();
      expect(mock.of("POST", /\/learn$/)).toHaveLength(1);
      note.learn_status = "learned";
      await expect(page.getByTestId("note-learn")).toContainText("Lumogis learned from this note.", {
        timeout: 15_000,
      });
      await expectNoPageHorizontalOverflow(page);
      await page.getByRole("button", { name: "Back" }).click();
      await expect(page.getByRole("button", { name: "Met Ada at Acme, learned" })).toBeVisible();
    });

    test("PL2 a note changed since it was learned offers Learn again", async ({ page }) => {
      mock.seed({ text: "edited since", learn_status: "changed" });
      await open(page);
      await page.getByRole("button", { name: /^edited since/ }).click();
      await expect(page.getByTestId("note-learn")).toContainText("Changed since Lumogis learned from it");
      await expect(page.getByRole("button", { name: "Learn again" })).toBeEnabled();
    });

    test("PL3 no Learn control on a checklist, an empty note or a note only on this device", async ({
      page,
      context,
    }) => {
      mock.seed({ title: "Groceries", text: "- [ ] milk" });
      await open(page);
      await page.getByRole("button", { name: /^Groceries/ }).click();
      await expect(page.getByTestId("note-chat-switch")).toBeVisible();
      await expect(page.getByTestId("note-learn")).toHaveCount(0);
      await page.getByRole("button", { name: "Back" }).click();

      await page.getByRole("button", { name: "New note" }).click();
      await expect(page.getByLabel("Note", { exact: true })).toBeFocused();
      await expect(page.getByTestId("note-learn")).toHaveCount(0);
      await page.getByRole("button", { name: "Back" }).click();
      await expect(page.getByTestId("capture-page")).toBeVisible();

      mock.serverDown = true;
      await context.setOffline(true);
      await page.waitForFunction(() => navigator.onLine === false);
      await page.getByRole("button", { name: "New note" }).click();
      await page.getByLabel("Note", { exact: true }).fill("only on this device");
      await expect(page).toHaveURL(/\/capture\/device\//);
      await expect(page.getByTestId("note-learn")).toHaveCount(0);
      mock.serverDown = false;
      await context.setOffline(false);
    });

    test("PM10 checklist: three items with Enter, one ticked; the card shows the open ones and the count", async ({
      page,
    }) => {
      mock.seed({ title: "Groceries", text: "" });
      await open(page);
      await page.getByRole("button", { name: /^Groceries/ }).click();
      await page.getByRole("button", { name: "Checklist" }).click();
      const items = page.getByRole("textbox", { name: "List item" });
      await expect(items).toBeFocused();
      await page.keyboard.type("milk");
      await page.keyboard.press("Enter");
      await page.keyboard.type("eggs");
      await page.keyboard.press("Enter");
      await page.keyboard.type("bread");
      await page.getByRole("checkbox", { name: "Tick eggs" }).click();
      await expect(page.getByRole("button", { name: "1 ticked item" })).toBeVisible();
      await expectNoPageHorizontalOverflow(page);
      await page.getByRole("button", { name: "Back" }).click();
      const card = page.getByRole("button", { name: /^Groceries/ });
      await expect(card).toContainText("milk");
      await expect(card).toContainText("bread");
      await expect(card).toContainText("+ 1 ticked item");
      await expect(card).not.toContainText("eggs");
    });

    test("PM11 pin puts the note under Pinned; unpinning takes the headings away", async ({ page }) => {
      mock.seed({ text: "first note" });
      mock.seed({ text: "second note" });
      await open(page);
      await page.getByRole("button", { name: /^second note/ }).click();
      await page.getByRole("button", { name: "Pin", exact: true }).click();
      await expect(page.getByTestId("note-status")).toHaveText("Saved", { timeout: 15_000 });
      await page.getByRole("button", { name: "Back" }).click();
      const pinned = page.getByRole("region", { name: "Pinned" });
      await expect(pinned.getByRole("button", { name: "second note, pinned" })).toBeVisible();
      await expect(page.getByRole("region", { name: "Others" }).getByTestId("note-card")).toHaveCount(1);
      await pinned.getByRole("button", { name: "second note, pinned" }).click();
      await page.getByRole("button", { name: "Unpin" }).click();
      await expect(page.getByTestId("note-status")).toHaveText("Saved", { timeout: 15_000 });
      await page.getByRole("button", { name: "Back" }).click();
      await expect(page.getByTestId("note-card")).toHaveCount(2);
      await expect(page.getByRole("heading", { name: "Pinned" })).toHaveCount(0);
    });

    test("PM12 search shows the matches, keeps ?q= in the URL, and Back from a note returns to them", async ({ page }) => {
      mock.seed({ text: "buy milk" });
      mock.seed({ text: "buy bread" });
      await open(page);
      await expect(page.getByTestId("note-card")).toHaveCount(2);
      await page.getByRole("textbox", { name: "Search your notes" }).fill("mil");
      await expect(page).toHaveURL(/\/capture\?q=mil$/);
      await expect(page.getByTestId("note-card")).toHaveCount(1);
      await page.getByRole("button", { name: /^buy milk/ }).click();
      await expect(page.getByLabel("Note", { exact: true })).toHaveValue("buy milk");
      await page.getByRole("button", { name: "Back" }).click();
      await expect(page).toHaveURL(/\/capture\?q=mil$/);
      await expect(page.getByTestId("note-card")).toHaveCount(1);
      await expect(page.getByRole("textbox", { name: "Search your notes" })).toHaveValue("mil");
      await expectNoPageHorizontalOverflow(page);
    });

    test("PM13 offline, the search says it covers this device only and lists this device's matches", async ({
      page,
      context,
    }) => {
      mock.seed({ text: "milk on the server" });
      await open(page);
      await expect(page.getByTestId("note-card")).toHaveCount(1);
      mock.serverDown = true;
      await context.setOffline(true);
      await page.waitForFunction(() => navigator.onLine === false);
      await page.getByRole("button", { name: "New note" }).click();
      await page.getByLabel("Note", { exact: true }).fill("milk written offline");
      await expect(page).toHaveURL(/\/capture\/device\//);
      await page.getByRole("button", { name: "Back" }).click();
      await page.getByRole("textbox", { name: "Search your notes" }).fill("milk");
      await expect(page.getByTestId("notes-search-offline")).toHaveText("Searching notes on this device only.");
      await expect(page.getByTestId("note-card")).toHaveCount(1);
      await expect(page.getByRole("button", { name: /milk written offline, not synced/ })).toBeVisible();
      mock.serverDown = false;
      await context.setOffline(false);
    });

    test("PM14 the note sits in a frame like its card; Use in chat and the bar follow the text and move down as it grows", async ({
      page,
    }) => {
      mock.seed({ title: "Boiler", text: "Service due every March.\nLast visit: 14 March." });
      await open(page);
      await page.getByRole("button", { name: /Boiler/ }).click();
      const frame = page.getByTestId("note-frame");
      await expect(frame).toBeVisible();
      // The same surface as the cards: a border and a radius.
      const look = await frame.evaluate((el) => {
        const cs = getComputedStyle(el);
        return { border: cs.borderTopWidth, radius: cs.borderTopLeftRadius };
      });
      expect(look.border).toBe("1px");
      expect(parseFloat(look.radius)).toBeGreaterThan(0);
      const body = page.getByLabel("Note", { exact: true });
      const sw = page.getByRole("switch", { name: "Use in chat" });
      const gap = async (): Promise<number> => (await sw.boundingBox())!.y - (await body.boundingBox())!.y;
      const before = await gap();
      // Just under a two-line body, not at the bottom of the window.
      expect(before).toBeLessThan(260);
      await body.press("End");
      await body.pressSequentially("\nmore\nmore\nmore\nmore\nmore\nmore\nmore\nmore\nmore\nmore");
      await expect.poll(gap).toBeGreaterThan(before + 150);
      await page.getByRole("button", { name: "About Use in chat" }).click();
      await expect(page.getByText(/For example, ask/)).toBeVisible();
      await expectNoPageHorizontalOverflow(page);
    });
  });
}

test.describe("the editor on a phone (mocked API)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
  test.setTimeout(60_000);

  test("PM7 the editor fits the screen, hides the tab bar, and its bar buttons are at least 44 px", async ({ page }) => {
    await install(page);
    await loginWithSmokeCredentials(page);
    await page.goto("/capture");
    await expect(page.locator(".lumogis-shell__bottom")).toHaveCount(1);
    await page.getByRole("button", { name: "New note" }).click();
    await expect(page.getByLabel("Note", { exact: true })).toBeVisible();
    await expect(page.locator(".lumogis-shell__bottom")).toHaveCount(0);
    await expectNoPageHorizontalOverflow(page);
    for (const name of ["Checklist", "Camera", "Photos", "Voice"]) {
      const box = await page.getByRole("button", { name, exact: true }).boundingBox();
      expect(box, `${name} is on screen`).not.toBeNull();
      expect(box!.width, `${name} width`).toBeGreaterThanOrEqual(44);
      expect(box!.height, `${name} height`).toBeGreaterThanOrEqual(44);
    }
  });
});
