// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1014 — chat tools in a real browser, at desktop and phone width: the ‹ 2/2 › arrows
// after an edit, "Fork from here", Markdown export, pinning, archiving, and the temporary chat.
//
// `/api/v1/conversations*`, `/api/v1/models` and `/api/v1/chat/completions` are MOCKED. The tree,
// the shown path, the copies a fork makes, the pin cap and what a temporary chat saves
// (nothing) are computed by Core and proved in pytest (test_chat_tree.py,
// test_api_v1_conversation_tools.py, test_chat_saved_live.py): asserting them against a stub
// would prove only the stub. This spec asserts what the BROWSER does: which request it sends,
// what it draws from a given detail, and what it downloads.
//
// Needs a signed-in stack like the other chat specs (skipped without smoke credentials).

import { readFileSync } from "node:fs";

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 }, hasTouch: false },
  // A phone: touch, so the chat list's rows have one "⋯" (LUM-1048 follow-up).
  { label: "390", size: { width: 390, height: 844 }, hasTouch: true },
] as const;

const MODELS = [{ id: "mock-a", label: "Mock A", enabled: true, is_local: true }];
const CHAT = "11111111-1111-4111-8111-111111111111";
const FORK = "99999999-9999-4999-8999-999999999999";
const Q_OLD = "00000000-0000-4000-8000-000000000001";
const Q_NEW = "00000000-0000-4000-8000-000000000003";

function msg(seq: number, role: "user" | "assistant", content: string, extra: Record<string, unknown> = {}) {
  return {
    message_id: `00000000-0000-4000-8000-${String(seq).padStart(12, "0")}`,
    seq,
    role,
    content,
    status: "complete",
    created_at: "2026-11-25T10:00:00Z",
    model: "mock-a",
    ...extra,
  };
}

const SIBLINGS = [Q_OLD, Q_NEW];
const PATHS: Record<string, unknown[]> = {
  [Q_OLD]: [msg(1, "user", "Original question", { siblings: SIBLINGS, siblings_differ: true }), msg(2, "assistant", "Answer to the original")],
  [Q_NEW]: [
    msg(3, "user", "Edited question", { siblings: SIBLINGS, siblings_differ: true }),
    msg(4, "assistant", "Answer to the edit", {
      thinking: "SECRET-THINKING",
      source_refs: [{ file_path: "/lib/00000000000000000000000000000000_report.pdf", document_id: 7, page_start: 3 }],
    }),
  ],
};

interface Stub {
  shown: string;
  pinned: boolean;
  archived: boolean;
  branchBodies: Array<Record<string, unknown>>;
  forkBodies: Array<Record<string, unknown>>;
  putBodies: Array<Record<string, unknown>>;
  completions: Array<Record<string, unknown>>;
}

function detail(stub: Stub, id = CHAT) {
  return {
    conversation_id: id,
    title: id === CHAT ? "Roof quote" : "Roof quote (fork)",
    summary: "",
    topics: [],
    entities: [],
    ended_at: "2026-11-25T10:00:00Z",
    scope: "personal",
    messages: id === CHAT ? PATHS[stub.shown] : [msg(1, "user", "Original question"), msg(2, "assistant", "Answer to the original")],
    model: "mock-a",
    read_only: false,
    share_status: "personal",
    is_owner: true,
    can_share: false,
    shared_summary: null,
    pinned: stub.pinned,
    archived: stub.archived,
  };
}

function summary(stub: Stub, id: string) {
  return {
    conversation_id: id,
    title: id === CHAT ? "Roof quote" : "Roof quote (fork)",
    summary: "",
    ended_at: "2026-11-25T10:00:00Z",
    scope: "personal",
    message_count: 2,
    is_owner: true,
    pinned: id === CHAT && stub.pinned,
    archived: id === CHAT && stub.archived,
  };
}

async function setup(page: Page): Promise<Stub> {
  const stub: Stub = { shown: Q_NEW, pinned: false, archived: false, branchBodies: [], forkBodies: [], putBodies: [], completions: [] };
  const ok = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/v1/models", (r) => r.fulfill(ok({ models: MODELS })));
  await page.route("**/api/v1/chat/completions", (r) => {
    stub.completions.push(r.request().postDataJSON() as Record<string, unknown>);
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model: "mock-a" };
    const events = [
      { ...base, choices: [{ index: 0, delta: { content: "A temporary answer." }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
    ];
    return r.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join(""),
    });
  });
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (r) => {
    // LUM-1048: the list reads two sections; the household one is empty here.
    if (new URL(r.request().url()).searchParams.get("section") === "household") {
      return r.fulfill(ok({ conversations: [], next_cursor: null, pinned: [] }));
    }
    if (new URL(r.request().url()).searchParams.get("archived") === "true") {
      return r.fulfill(ok({ conversations: stub.archived ? [summary(stub, CHAT)] : [], next_cursor: null, pinned: [] }));
    }
    const rows = stub.pinned || stub.archived ? [] : [summary(stub, CHAT)];
    const pinned = stub.pinned ? [summary(stub, CHAT)] : [];
    return r.fulfill(ok({ conversations: rows, next_cursor: null, pinned, has_archived: stub.archived }));
  });
  await page.route(/\/api\/v1\/conversations\/[^/?]+\/branch$/, (r) => {
    const body = r.request().postDataJSON() as Record<string, unknown>;
    stub.branchBodies.push(body);
    stub.shown = String(body.message_id);
    return r.fulfill(ok(detail(stub)));
  });
  await page.route(/\/api\/v1\/conversations\/[^/?]+\/fork$/, (r) => {
    stub.forkBodies.push(r.request().postDataJSON() as Record<string, unknown>);
    return r.fulfill(ok(summary(stub, FORK), 201));
  });
  await page.route(/\/api\/v1\/conversations\/[^/?]+(\?.*)?$/, (r) => {
    const method = r.request().method();
    const id = r.request().url().split("/").pop()!.split("?")[0]!;
    if (method === "PUT") {
      const body = r.request().postDataJSON() as Record<string, unknown>;
      stub.putBodies.push(body);
      if (typeof body.pinned === "boolean") stub.pinned = body.pinned;
      if (typeof body.archived === "boolean") stub.archived = body.archived;
      return r.fulfill(ok(summary(stub, id)));
    }
    if (method !== "GET") return r.fulfill(ok({}, 202));
    return r.fulfill(ok(detail(stub, id)));
  });
  return stub;
}

// LUM-1041: follow-up suggestions are on by default; answer them empty so a mocked answer never
// asks the live stack behind this page for a real generation. No assertion depends on them.
test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/chat/followups", (r) =>
    r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ suggestions: [], skipped: null }) }),
  );
});

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1014 chat tools (${vp.label})`, () => {
    test.use({ viewport: vp.size, hasTouch: vp.hasTouch, acceptDownloads: true });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("edit keeps both versions: the arrows switch back through POST /branch", async ({ page }) => {
      const stub = await setup(page);
      await loginWithSmokeCredentials(page);
      await page.goto(`/chat/${CHAT}`);
      await expect(page.getByText("Answer to the edit")).toBeVisible({ timeout: 30_000 });
      await expect(page.getByText("Version 2 of 2")).toBeAttached();
      await page.getByRole("button", { name: "Previous version" }).click();
      await expect(page.getByText("Answer to the original")).toBeVisible({ timeout: 15_000 });
      expect(stub.branchBodies).toEqual([{ message_id: Q_OLD }]);
    });

    test("fork from an answer opens the new chat", async ({ page }) => {
      const stub = await setup(page);
      await loginWithSmokeCredentials(page);
      await page.goto(`/chat/${CHAT}`);
      await expect(page.getByText("Answer to the edit")).toBeVisible({ timeout: 30_000 });
      // LUM-1047: Fork moved into the answer's "More actions" menu.
      await page.getByLabel("assistant message").last().getByRole("button", { name: "More actions" }).click();
      await page.getByRole("menuitem", { name: "Fork from here" }).click();
      await expect(page).toHaveURL(new RegExp(`/chat/${FORK}$`), { timeout: 15_000 });
      expect(stub.forkBodies).toHaveLength(1);
    });

    test("export downloads Markdown with sources and without thinking", async ({ page }) => {
      await setup(page);
      await loginWithSmokeCredentials(page);
      await page.goto(`/chat/${CHAT}`);
      await expect(page.getByText("Answer to the edit")).toBeVisible({ timeout: 30_000 });
      // LUM-1047: Export moved into the top bar's "Chat options" menu.
      await page.getByRole("button", { name: "Chat options", exact: true }).click();
      const [download] = await Promise.all([
        page.waitForEvent("download"),
        page.getByRole("menuitem", { name: "Markdown (.md)" }).click(),
      ]);
      const text = readFileSync((await download.path())!, "utf8");
      expect(text).toContain("# Roof quote");
      expect(text).toContain("Sources: report.pdf");
      expect(text).not.toContain("SECRET-THINKING");
    });

    test("pin moves a chat to Pinned", async ({ page }) => {
      const stub = await setup(page);
      await loginWithSmokeCredentials(page);
      await page.goto(`/chat/${CHAT}`);
      await expect(page.getByText("Answer to the edit")).toBeVisible({ timeout: 30_000 });
      if (vp.size.width < 900) await page.getByRole("button", { name: "Chats" }).click();
      if (vp.hasTouch) {
        // On a phone the row's actions are in its "Chat options" sheet.
        await page.getByRole("button", { name: "Chat options for Roof quote" }).first().click();
        await page.getByRole("dialog", { name: "Roof quote" }).getByRole("button", { name: "Pin", exact: true }).click();
      } else {
        // With a mouse they are in its "⋯" menu (LUM-1095).
        await page.getByRole("button", { name: "Actions for Roof quote" }).first().click();
        await page.getByRole("menuitem", { name: "Pin", exact: true }).click();
      }
      await expect.poll(() => stub.putBodies).toEqual([{ pinned: true }]);
      await expect(page.getByTestId("pinned-chats").first()).toContainText("Pinned");
    });

    test("archive moves a chat under Archived, and Bring back returns it", async ({ page }) => {
      const stub = await setup(page);
      await loginWithSmokeCredentials(page);
      await page.goto(`/chat/${CHAT}`);
      await expect(page.getByText("Answer to the edit")).toBeVisible({ timeout: 30_000 });
      if (vp.size.width < 900) await page.getByRole("button", { name: "Chats" }).click();
      const rowAction = async (name: string): Promise<void> => {
        if (vp.hasTouch) {
          await page.getByRole("button", { name: "Chat options for Roof quote" }).first().click();
          await page.getByRole("dialog", { name: "Roof quote" }).getByRole("button", { name, exact: true }).click();
        } else {
          await page.getByRole("button", { name: "Actions for Roof quote" }).first().click();
          await page.getByRole("menuitem", { name, exact: true }).click();
        }
      };
      await rowAction("Archive");
      // The open chat stays, and says it is archived.
      await expect(page.getByTestId("chat-archived-line")).toBeAttached();
      const archivedRow = page.getByRole("button", { name: "Archived", exact: true });
      await archivedRow.click();
      await expect(page.getByRole("button", { name: "Back to chats" })).toBeFocused();
      await rowAction("Bring back");
      await expect(page.getByText("No archived chats.")).toBeVisible();
      await page.getByRole("button", { name: "Back to chats" }).click();
      await expect(archivedRow).toHaveCount(0);
      await expect(page.getByTestId("chat-archived-line")).toHaveCount(0);
      expect(stub.putBodies).toEqual([{ archived: true }, { archived: false }]);
    });

    test("a temporary chat sends no conversation id, shows the banner and is empty after a reload", async ({ page }) => {
      const stub = await setup(page);
      await loginWithSmokeCredentials(page);
      await page.goto(`/chat/${CHAT}`); // a last-open chat exists
      await expect(page.getByText("Answer to the edit")).toBeVisible({ timeout: 30_000 });
      await page.goto("/chat/temporary");
      await expect(page.getByTestId("temporary-chat-banner")).toBeVisible({ timeout: 30_000 });
      await expect(page.getByRole("button", { name: /attach/i })).toHaveCount(0);
      await page.getByLabel("Message", { exact: true }).fill("Just between us");
      await page.getByRole("button", { name: "Send" }).click();
      await expect(page.getByText("A temporary answer.")).toBeVisible({ timeout: 15_000 });
      await expect(page).toHaveURL(/\/chat\/temporary$/);
      expect(Object.keys(stub.completions[0]!).sort()).toEqual(["messages", "model", "stream"]);
      page.on("dialog", (d) => void d.accept()); // the browser's own reload warning (beforeunload), which stays native
      await page.reload();
      await expect(page.getByTestId("temporary-chat-banner")).toBeVisible({ timeout: 30_000 });
      await expect(page.getByText("A temporary answer.")).toHaveCount(0);
    });
  });
}
