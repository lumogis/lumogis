// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1017 — attach a file or photo in a chat, in a real browser, at desktop and phone width:
// the paperclip (the hidden file input), drag and drop, pasting a picture, the chips going
// Uploading -> Reading -> Ready, a Send pressed while a file is still being read (it waits and
// goes once), the note under an answer when the model cannot see photos, and on a phone that
// the paperclip is reachable and the input offers the camera and gallery by itself (no `capture`).
//
// `/api/v1/chat/attachments*`, `/api/v1/ingest/limits`, `/api/v1/models`,
// `/api/v1/chat/completions` and `/api/v1/conversations/*` are MOCKED. What Core decides is NOT
// claimed here, because a mocked route can only echo what the test put in it (a vacuous test):
//   * the token budget and which files fit,
//   * binding a file to a message and the chat it belongs to (isolation between members),
//   * the Library copy (`kept` / `filing` / ...), who may open it, and the size/type limits,
//   * resizing a photo, stripping its metadata, and whether the model got the picture.
// Those are server logic, proved by the orchestrator tests (orchestrator/tests/test_chat_attachments*.py
// and test_chat_attachments_live.py). This spec asserts only browser behaviour: which request the
// page sends (the `attachment_ids`), what the chips and the bubble show for what the mocks return,
// and that the file input is reachable. The one test of the real upload (XHR + FormData + Bearer
// against real Core) is the extra step in chat-saved-live.spec.ts.
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials).

import { test, expect, type Locator, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const LIMITS = {
  max_file_bytes: 200 * 1024 * 1024,
  max_image_bytes: 20 * 1024 * 1024,
  max_image_pixels: 40_000_000,
  document_extensions: [".txt", ".pdf", ".md"],
  image_extensions: [".jpg", ".jpeg", ".png", ".webp"],
  image_mime_types: ["image/jpeg", "image/png", "image/webp"],
  ocr_enabled: true,
  max_attachments_per_message: 10,
  chat_ocr_max_pages: 20,
};

const DOCUMENT_ID = 7;

interface Row {
  message_id: string;
  seq: number;
  role: "user" | "assistant";
  content: string;
  status: "complete";
  created_at: string;
  model: string | null;
  attachments?: unknown[];
}

interface AttachmentState {
  attachment_id: string;
  filename: string;
  kind: "document" | "image";
  /** What GET reports. Flipped by the test. */
  status: "reading" | "ready";
}

/** A tiny stateful stand-in for Core's attachments and saved chat: just enough for the page. */
class Mock {
  id = "";
  rows: Row[] = [];
  bodies: Array<Record<string, unknown>> = [];
  attachments = new Map<string, AttachmentState>();
  uploads = 0;
  nextAttachmentStatus: "reading" | "ready" = "reading";
  acceptsImages = true;
  /** When set, the upload route waits for this before answering (so Uploading can be seen). */
  uploadGate: Promise<void> | null = null;
  /** What Core says the model got of each file (`lumogis.attachments` on the first chunk). */
  turnInfo: Array<{ attachment_id: string; image_sent: boolean; text: "whole" | "partial" | "none" }> | null = null;
  reply = "It is a short note.";

  attachmentBody(a: AttachmentState): Record<string, unknown> {
    return {
      attachment_id: a.attachment_id,
      filename: a.filename,
      kind: a.kind,
      mime_type: a.kind === "image" ? "image/png" : "text/plain",
      size_bytes: 12,
      status: a.status,
      error: null,
      has_text: a.kind === "document",
      text_truncated: false,
      ocr_pages_skipped: 0,
      pages_read_limit: null,
    };
  }

  async upload(route: Route): Promise<void> {
    if (this.uploadGate) await this.uploadGate;
    // The multipart body holds the file name; the mock only needs it to echo.
    const raw = route.request().postDataBuffer()?.toString("latin1") ?? "";
    const name = /filename="([^"]+)"/.exec(raw)?.[1] ?? "file.txt";
    this.uploads += 1;
    const a: AttachmentState = {
      attachment_id: `att-${this.uploads}`,
      filename: name,
      kind: /\.(png|jpe?g|webp)$/i.test(name) ? "image" : "document",
      status: this.nextAttachmentStatus,
    };
    this.attachments.set(a.attachment_id, a);
    await route.fulfill({ status: 202, contentType: "application/json", body: JSON.stringify(this.attachmentBody(a)) });
  }

  poll(route: Route): Promise<void> {
    const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/").pop() ?? "");
    const a = this.attachments.get(id);
    if (!a) return route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ detail: "not_found" }) });
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(this.attachmentBody(a)) });
  }

  /** Every uploaded file becomes ready, as Core's read finishing would make it. */
  makeReady(): void {
    for (const a of this.attachments.values()) a.status = "ready";
    this.nextAttachmentStatus = "ready";
  }

  turn(route: Route): Promise<void> {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    this.bodies.push(body);
    this.id = body.conversation_id as string;
    const ids = (body.attachment_ids as string[] | undefined) ?? [];
    const wire = body.messages as Array<{ content: string }>;
    const userId = body.user_message_id as string;
    const assistantId = `a-${this.bodies.length}-${userId}`;
    const attached = ids.map((aid) => {
      const a = this.attachments.get(aid);
      return {
        attachment_id: aid,
        filename: a?.filename ?? aid,
        kind: a?.kind ?? "document",
        document_id: DOCUMENT_ID,
        library: "kept" as const,
      };
    });
    const mk = (role: Row["role"], id: string, content: string, extra: Partial<Row> = {}): Row => ({
      message_id: id,
      seq: this.rows.length + 1,
      role,
      content,
      status: "complete",
      created_at: "2026-11-24T10:00:00Z",
      model: "mock-a",
      ...extra,
    });
    this.rows.push(mk("user", userId, wire[wire.length - 1]!.content, attached.length > 0 ? { attachments: attached } : {}));
    this.rows.push(mk("assistant", assistantId, this.reply));
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "mock-a" };
    const first = {
      ...base,
      choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }],
      lumogis: {
        conversation: { conversation_id: this.id, user_message_id: userId, assistant_message_id: assistantId },
        ...(this.turnInfo ? { attachments: this.turnInfo } : {}),
      },
    };
    const events = [
      first,
      { ...base, choices: [{ index: 0, delta: { content: this.reply }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
    ];
    const sse = [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join("");
    return route.fulfill({ status: 200, contentType: "text/event-stream", body: sse });
  }
}

async function setup(page: Page, mock: Mock): Promise<void> {
  await page.route("**/api/v1/models", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        models: [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true, accepts_images: mock.acceptsImages }],
      }),
    }),
  );
  await page.route("**/api/v1/ingest/limits", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(LIMITS) }),
  );
  await page.route(/\/api\/v1\/chat\/attachments(\?.*)?$/, (route) =>
    route.request().method() === "POST" ? mock.upload(route) : route.fulfill({ status: 405, body: "" }),
  );
  await page.route(/\/api\/v1\/chat\/attachments\/[^/?]+(\?.*)?$/, (route) =>
    route.request().method() === "GET"
      ? mock.poll(route)
      : route.fulfill({ status: 204, body: "" }),
  );
  await page.route("**/api/v1/chat/completions", (route) => mock.turn(route));
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ conversations: [], next_cursor: null }) }),
  );
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (route) => {
    if (route.request().method() !== "GET") return route.fulfill({ status: 202, contentType: "application/json", body: "{}" });
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversation_id: mock.id,
        title: "Chat",
        summary: "",
        topics: [],
        entities: [],
        ended_at: "2026-11-24T10:00:00Z",
        scope: "personal",
        messages: mock.rows,
        model: "mock-a",
        read_only: false,
        share_status: "personal",
        is_owner: true,
        can_share: false,
        shared_summary: null,
      }),
    });
  });
}

async function openFreshChat(page: Page): Promise<void> {
  await loginWithSmokeCredentials(page);
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
  if (!(await page.getByTestId("chat-home").isVisible().catch(() => false))) {
    await page.getByRole("button", { name: /^(New chat|Start a new chat)$/ }).first().click();
  }
  await expect(page.getByRole("combobox", { name: "Model" })).toBeVisible({ timeout: 30_000 });
  // The picker is built from the limits; wait for them so the file input has its `accept`.
  await expect(page.getByTestId("chat-attach-input")).toHaveAttribute("accept", /\.pdf/, { timeout: 15_000 });
}

const attachInput = (page: Page): Locator => page.getByTestId("chat-attach-input");
const chips = (page: Page): Locator => page.getByTestId("attachment-chip");
const messageBox = (page: Page): Locator => page.getByLabel("Message", { exact: true });

const txt = (name = "letter.txt") => ({ name, mimeType: "text/plain", buffer: Buffer.from("Dear me, rent is due on the 3rd.\n") });
const png = (name = "photo.png") => ({
  name,
  mimeType: "image/png",
  // A valid 1x1 PNG.
  buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64"),
});

// LUM-1041: follow-up suggestions are on by default; answer them empty so a mocked answer never
// asks the live stack behind this page for a real generation. No assertion depends on them.
test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/chat/followups", (r) =>
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ suggestions: [], skipped: null }) }),
  );
});

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1017 attach a file or photo in a chat (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("paperclip: Uploading, Reading, Ready; Send names the file; the bubble chip links to the Library page", async ({ page }) => {
      const mock = new Mock();
      let release!: () => void;
      mock.uploadGate = new Promise<void>((r) => (release = r));
      await setup(page, mock);
      await openFreshChat(page);

      await attachInput(page).setInputFiles(txt());
      await expect(chips(page)).toHaveCount(1);
      await expect(chips(page).first()).toHaveAttribute("data-phase", "uploading");
      await expect(chips(page).first()).toContainText("letter.txt");
      await expect(chips(page).first()).toContainText(/Uploading/);

      release();
      await expect(chips(page).first()).toHaveAttribute("data-phase", "reading");
      await expect(chips(page).first()).toContainText("Reading…");

      mock.makeReady();
      await expect(chips(page).first()).toHaveAttribute("data-phase", "ready", { timeout: 10_000 });
      await expect(chips(page).first()).toContainText("Ready");

      await messageBox(page).fill("When is the rent due?");
      await page.getByRole("button", { name: "Send" }).click();

      await expect(page.getByLabel("assistant message").first()).toContainText(mock.reply, { timeout: 15_000 });
      expect(mock.bodies).toHaveLength(1);
      expect(mock.bodies[0]!.attachment_ids).toEqual(["att-1"]);
      // The chip left the composer and sits on the question, linked to the Library copy.
      await expect(chips(page)).toHaveCount(0);
      const link = page.getByLabel("user message").getByRole("link", { name: /letter\.txt/ });
      await expect(link).toHaveAttribute("href", `/documents/${DOCUMENT_ID}`, { timeout: 15_000 });
    });

    test("drop: files dragged onto the page become chips", async ({ page }) => {
      const mock = new Mock();
      mock.nextAttachmentStatus = "ready";
      await setup(page, mock);
      await openFreshChat(page);

      const dataTransfer = await page.evaluateHandle(() => {
        const dt = new DataTransfer();
        dt.items.add(new File(["dropped words"], "dropped.txt", { type: "text/plain" }));
        return dt;
      });
      const pageRoot = page.getByTestId("chat-page");
      await pageRoot.dispatchEvent("dragenter", { dataTransfer });
      await expect(page.getByText("Drop to attach")).toBeVisible();
      await pageRoot.dispatchEvent("drop", { dataTransfer });

      await expect(chips(page)).toHaveCount(1);
      await expect(chips(page).first()).toContainText("dropped.txt");
      await expect(chips(page).first()).toHaveAttribute("data-phase", "ready", { timeout: 10_000 });
      await expect(page.getByText("Drop to attach")).toHaveCount(0);
    });

    test("paste: a picture pasted into the message box becomes a chip, and pasted text stays text", async ({ page }) => {
      const mock = new Mock();
      mock.nextAttachmentStatus = "ready";
      await setup(page, mock);
      await openFreshChat(page);

      await messageBox(page).evaluate((el) => {
        const dt = new DataTransfer();
        dt.items.add(new File([new Uint8Array([137, 80, 78, 71])], "pasted.png", { type: "image/png" }));
        el.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
      });
      await expect(chips(page)).toHaveCount(1);
      await expect(chips(page).first()).toContainText("pasted.png");

      // A table copied from a spreadsheet carries text and a picture: the text wins, no new chip.
      await messageBox(page).evaluate((el) => {
        const dt = new DataTransfer();
        dt.setData("text/plain", "a\tb\n1\t2");
        dt.items.add(new File([new Uint8Array([137, 80, 78, 71])], "table.png", { type: "image/png" }));
        el.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
      });
      await expect(chips(page)).toHaveCount(1);
    });

    test("waiting: Send while a file is still being read waits, then sends once when it is ready", async ({ page }) => {
      const mock = new Mock(); // uploads answer `reading`
      await setup(page, mock);
      await openFreshChat(page);

      await attachInput(page).setInputFiles(txt());
      await expect(chips(page).first()).toHaveAttribute("data-phase", "reading");
      await messageBox(page).fill("When is the rent due?");
      await page.getByRole("button", { name: "Send" }).click();

      await expect(page.getByText("Waiting for letter.txt to be read…")).toBeVisible();
      expect(mock.bodies).toHaveLength(0);
      await expect(messageBox(page)).toHaveValue("When is the rent due?");

      mock.makeReady();
      await expect(page.getByLabel("assistant message").first()).toContainText(mock.reply, { timeout: 15_000 });
      expect(mock.bodies).toHaveLength(1);
      expect(mock.bodies[0]!.attachment_ids).toEqual(["att-1"]);
      await expect(page.getByText(/Waiting for/)).toHaveCount(0);
    });

    test("a model that cannot see photos: a hint beside the chip and a note under the answer", async ({ page }) => {
      const mock = new Mock();
      mock.acceptsImages = false;
      mock.nextAttachmentStatus = "ready";
      mock.turnInfo = [{ attachment_id: "att-1", image_sent: false, text: "none" }];
      await setup(page, mock);
      await openFreshChat(page);

      await attachInput(page).setInputFiles(png());
      await expect(chips(page).first()).toHaveAttribute("data-phase", "ready", { timeout: 10_000 });
      await expect(page.getByText("This model reads the text in photos.")).toBeVisible();

      await messageBox(page).fill("What is this?");
      await page.getByRole("button", { name: "Send" }).click();
      await expect(page.getByLabel("assistant message").first()).toContainText(mock.reply, { timeout: 15_000 });
      await expect(page.getByTestId("chat-attachment-note")).toContainText("This model can't see images", { timeout: 15_000 });
    });

    test("the paperclip is reachable, and the file input has no capture attribute", async ({ page }) => {
      const mock = new Mock();
      await setup(page, mock);
      await openFreshChat(page);

      const clip = page.getByRole("button", { name: "Attach a file or photo" });
      await expect(clip).toBeVisible();
      const box = await clip.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(vp.size.width);
      // On a phone `capture` would force the camera and hide the gallery; leaving it off lets the
      // browser offer camera, gallery and files.
      await expect(attachInput(page)).not.toHaveAttribute("capture", /.*/);
      await expect(attachInput(page)).toHaveAttribute("multiple", "");
    });
  });
}
