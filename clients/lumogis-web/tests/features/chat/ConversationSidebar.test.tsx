// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the chat list on saved chats (LUM-994): list, "Show more", the open
// row, inline rename (optimistic, rolled back on failure), Delete, and who may do
// what. Newest-first ordering and paging boundaries are Core's (pytest); the page
// only renders the order it is given.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import type { ConversationSearchHit } from "../../../src/api/conversations";
import { AccessTokenStore } from "../../../src/api/tokens";
import { Sheet, SheetContent, SheetTitle } from "../../../src/components/ui/sheet";
import { ChatListPanel, ConversationSidebar, subtitleFor } from "../../../src/features/chat/ConversationSidebar";
import { groupConversationByEndedAt } from "../../../src/features/chat/conversationGroups";
import { archivedConversationListQueryKey } from "../../../src/features/chat/useConversations";


/**
 * LUM-1095: with a mouse, a row's actions sit in one "⋯" menu beside the title. Open it for
 * `title` and pick `item`.
 */
async function rowAction(user: ReturnType<typeof userEvent.setup>, title: string, item: string): Promise<void> {
  await user.click(await screen.findByRole("button", { name: `Actions for ${title}` }));
  await user.click(await screen.findByRole("menuitem", { name: item }));
}

describe("groupConversationByEndedAt", () => {
  const now = new Date("2026-06-01T15:00:00Z").getTime();

  it("groups today", () => {
    const iso = new Date("2026-06-01T10:00:00Z").toISOString();
    expect(groupConversationByEndedAt(iso, now)).toBe("today");
  });

  it("groups yesterday", () => {
    const iso = new Date("2026-05-31T12:00:00Z").toISOString();
    expect(groupConversationByEndedAt(iso, now)).toBe("yesterday");
  });
});

const A = "11111111-1111-4111-8111-111111111111";
const B = "22222222-2222-4222-8222-222222222222";
const C = "33333333-3333-4333-8333-333333333333";

function row(id: string, over: Record<string, unknown> = {}) {
  return {
    conversation_id: id,
    title: `Chat ${id.slice(0, 1)}`,
    summary: "",
    ended_at: new Date().toISOString(),
    scope: "personal",
    message_count: 2,
    ...over,
  };
}

interface Req {
  method: string;
  path: string;
  search: string;
  body: Record<string, unknown> | null;
}

type Handler = (req: Req) => Response | Promise<Response> | undefined;

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/**
 * An ApiClient on a scripted network; `handler` answers the non-list routes, `pages` the
 * "mine" list and `household` the "Shared with the household" list (LUM-1048).
 * Like Core, the list stops showing a chat once a DELETE for it succeeded and shows the
 * title a PUT gave it, so a refetch after an action does not undo it.
 */
function setup(
  pages: unknown[],
  handler: Handler = () => undefined,
  household: unknown[] = [{ conversations: [], next_cursor: null }],
) {
  const requests: Req[] = [];
  const deleted = new Set<string>();
  const titles = new Map<string, string>();
  const fetchImpl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(String(input), "http://x");
    const req: Req = {
      method: init?.method ?? "GET",
      path: url.pathname,
      search: url.search,
      body: typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null,
    };
    requests.push(req);
    const custom = handler(req);
    if (custom !== undefined) {
      const res = await custom;
      const id = req.path.split("/").pop() ?? "";
      if (res.ok && req.method === "DELETE") deleted.add(id);
      if (res.ok && req.method === "PUT" && typeof req.body?.title === "string") titles.set(id, req.body.title);
      return res;
    }
    if (req.method === "GET" && req.path === "/api/v1/conversations") {
      // Which page: the first request has no cursor; a later page follows the cursor.
      const source = url.searchParams.get("section") === "household" ? household : pages;
      const page = source[Math.min(url.searchParams.has("cursor") ? 1 : 0, source.length - 1)] as {
        conversations: Array<{ conversation_id: string; title: string }>;
      };
      return json(200, {
        ...page,
        conversations: page.conversations
          .filter((c) => !deleted.has(c.conversation_id))
          .map((c) => ({ ...c, title: titles.get(c.conversation_id) ?? c.title })),
      });
    }
    throw new Error(`unexpected fetch: ${req.method} ${req.path}`);
  };
  const client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as unknown as typeof fetch });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return { client, qc, requests };
}

function renderSidebar(
  ctx: ReturnType<typeof setup>,
  props: Partial<Parameters<typeof ConversationSidebar>[0]> = {},
) {
  const onOpen = vi.fn();
  const onDeleted = vi.fn();
  const view = render(
    <QueryClientProvider client={ctx.qc}>
      <ConversationSidebar client={ctx.client} onOpen={onOpen} onDeleted={onDeleted} {...props} />
    </QueryClientProvider>,
  );
  return { ...view, onOpen, onDeleted };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ConversationSidebar", () => {
  it("says so when you have no chats yet, with no 'Summarising…' placeholder", async () => {
    renderSidebar(setup([{ conversations: [] }]));
    expect(await screen.findByText(/Chats you start show up here/)).toBeTruthy();
    expect(screen.queryByText("Summarising…")).toBeNull();
    expect(screen.queryByTestId("pending-summary")).toBeNull();
  });

  it("lists saved chats from the first message: the summary line is there only once Core made one", async () => {
    renderSidebar(
      setup([
        {
          conversations: [
            row(A, { title: "Brand new chat", summary: "" }),
            row(B, { title: "Older chat", summary: "Quote for the garage roof." }),
          ],
        },
      ]),
    );
    const fresh = await screen.findByRole("button", { name: /^Brand new chat/ });
    expect(fresh).toHaveTextContent(/^Brand new chat$/);
    expect(screen.getByRole("button", { name: /^Older chat/ })).toHaveTextContent("Quote for the garage roof.");
    expect(screen.getByText("Today")).toBeInTheDocument();
  });

  it("marks the open chat's row and opens a row on click", async () => {
    const user = userEvent.setup();
    const { onOpen } = renderSidebar(setup([{ conversations: [row(A), row(B)] }]), { activeId: B });
    const open = await screen.findByRole("button", { name: /^Chat 2/ });
    expect(open).toHaveAttribute("aria-current", "true");
    const other = screen.getByRole("button", { name: /^Chat 1/ });
    expect(other).not.toHaveAttribute("aria-current");
    await user.click(other);
    expect(onOpen).toHaveBeenCalledWith(A);
  });

  it("Show more reads the next page with its cursor and appends it; the button goes when there is no more", async () => {
    const user = userEvent.setup();
    const ctx = setup([
      { conversations: [row(A)], next_cursor: "cur-1" },
      { conversations: [row(B)], next_cursor: null },
    ]);
    renderSidebar(ctx);
    await user.click(await screen.findByRole("button", { name: "Show more" }));
    expect(await screen.findByRole("button", { name: /^Chat 2/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Chat 1/ })).toBeInTheDocument();
    const mineGets = ctx.requests.filter((r) => r.path === "/api/v1/conversations" && r.search.includes("section=mine"));
    expect(mineGets[1]!.search).toContain("cursor=cur-1");
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("offers Rename, Share and Delete only on chats you own (a household-shared row is read-only)", async () => {
    const mine = row(A, { title: "My roof chat" });
    const shared = row(B, { title: "Anna's roof chat", is_owner: false, share_status: "shared" });
    renderSidebar(setup([{ conversations: [mine] }], undefined, [{ conversations: [shared] }]));
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Actions for My roof chat" }));
    for (const name of ["Share with household", "Rename", "Delete chat"]) {
      expect(await screen.findByRole("menuitem", { name })).toBeInTheDocument();
    }
    expect(screen.queryByRole("button", { name: "Actions for Anna's roof chat" })).toBeNull();
  });
});

describe("ConversationSidebar rename", () => {
  it("Enter saves: the list shows the new title at once, before Core answers", async () => {
    const user = userEvent.setup();
    let release: (r: Response) => void = () => undefined;
    const pending = new Promise<Response>((resolve) => {
      release = resolve;
    });
    const ctx = setup([{ conversations: [row(A, { title: "Old name" })] }], (req) =>
      req.method === "PUT" ? pending : undefined,
    );
    renderSidebar(ctx);
    await rowAction(user, "Old name", "Rename");
    const field = screen.getByRole("textbox", { name: "Chat title" });
    expect(field).toHaveValue("Old name");
    await user.clear(field);
    await user.type(field, "  New name  {Enter}");

    // Optimistic: shown while the PUT is still unanswered.
    expect(await screen.findByRole("button", { name: /^New name/ })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Chat title" })).toBeNull();
    const put = ctx.requests.find((r) => r.method === "PUT")!;
    expect(put.path).toBe(`/api/v1/conversations/${A}`);
    expect(put.body).toEqual({ title: "New name" });

    release(json(200, row(A, { title: "New name" })));
    await waitFor(() => expect(screen.getByRole("button", { name: /^New name/ })).toBeInTheDocument());
  });

  it("Esc cancels: no request, the title is unchanged", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Keep me" })] }]);
    renderSidebar(ctx);
    await rowAction(user, "Keep me", "Rename");
    await user.type(screen.getByRole("textbox", { name: "Chat title" }), " changed");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("textbox", { name: "Chat title" })).toBeNull();
    expect(screen.getByRole("button", { name: /^Keep me/ })).toHaveTextContent(/^Keep me$/);
    expect(ctx.requests.some((r) => r.method === "PUT")).toBe(false);
  });

  it("Esc in the phone drawer cancels the rename only; the drawer stays open", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Keep me" })] }]);
    const onOpenChange = vi.fn();
    render(
      <QueryClientProvider client={ctx.qc}>
        <Sheet open onOpenChange={onOpenChange}>
          <SheetContent side="left">
            <SheetTitle>Chats</SheetTitle>
            <ConversationSidebar client={ctx.client} onOpen={vi.fn()} onDeleted={vi.fn()} />
          </SheetContent>
        </Sheet>
      </QueryClientProvider>,
    );
    await rowAction(user, "Keep me", "Rename");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("textbox", { name: "Chat title" })).toBeNull();
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog", { name: "Chats" })).toBeInTheDocument();
  });

  it("Rename from a row's menu keeps focus in the title box after another menu was opened (LUM-1095)", async () => {
    const user = userEvent.setup();
    renderSidebar(setup([{ conversations: [row(A, { title: "First" }), row(B, { title: "Second" })] }]));
    await user.click(await screen.findByRole("button", { name: "Actions for First" }));
    await screen.findByRole("menuitem", { name: "Rename" });
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
    await rowAction(user, "Second", "Rename");
    const field = await screen.findByRole("textbox", { name: "Chat title" });
    await waitFor(() => expect(field).toHaveFocus());
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByRole("textbox", { name: "Chat title" })).toHaveFocus();
  });

  it("an empty or unchanged title is not sent", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Same" })] }]);
    renderSidebar(ctx);
    await rowAction(user, "Same", "Rename");
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Chat title" })).toHaveFocus());
    await user.keyboard("{Enter}");
    await rowAction(user, "Same", "Rename");
    await user.clear(screen.getByRole("textbox", { name: "Chat title" }));
    await user.keyboard("{Enter}");
    expect(ctx.requests.some((r) => r.method === "PUT")).toBe(false);
  });

  it("a refused rename rolls the title back and says so, before any refetch could hide it", async () => {
    const user = userEvent.setup();
    // After the refusal the page asks for the list again; hold that answer, so the only thing
    // that can put the old title back is the rollback itself.
    let holdListReads = false;
    const ctx = setup([{ conversations: [row(A, { title: "Old name" })] }], (req) => {
      if (req.method === "PUT") return json(422, { detail: { error: "invalid_title" } });
      if (holdListReads && req.method === "GET" && req.path === "/api/v1/conversations") return new Promise<Response>(() => undefined);
      return undefined;
    });
    renderSidebar(ctx);
    await rowAction(user, "Old name", "Rename");
    const field = screen.getByRole("textbox", { name: "Chat title" });
    await user.clear(field);
    holdListReads = true;
    await user.type(field, "Bad name{Enter}");

    expect(await screen.findByRole("alert")).toHaveTextContent(/Could not rename/);
    expect(screen.getByRole("button", { name: /^Old name/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Bad name/ })).toBeNull();
  });
});

/** Click a button in the confirmation dialog that Delete opened. */
async function answerDelete(user: ReturnType<typeof userEvent.setup>, button: "Delete chat" | "Cancel"): Promise<void> {
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog).toHaveTextContent("Delete this chat?");
  expect(dialog).toHaveTextContent("It is deleted for good, with its messages and what Lumogis learned only from it.");
  await user.click(within(dialog).getByRole("button", { name: button }));
}

describe("ConversationSidebar delete", () => {
  it("removes the row, calls DELETE, and tells the page which chat went", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Doomed" }), row(B, { title: "Stays" })] }], (req) =>
      req.method === "DELETE" ? json(200, { deleted: true, conversation_id: A, partial: false }) : undefined,
    );
    const { onDeleted } = renderSidebar(ctx, { activeId: A });
    await rowAction(user, "Doomed", "Delete chat");
    await answerDelete(user, "Delete chat");
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Doomed/ })).toBeNull());
    expect(screen.getByRole("button", { name: /^Stays/ })).toBeInTheDocument();
    expect(ctx.requests.find((r) => r.method === "DELETE")!.path).toBe(`/api/v1/conversations/${A}`);
    expect(onDeleted).toHaveBeenCalledWith(A);
  });

  it("does nothing when you decline the confirmation", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Safe" })] }]);
    const { onDeleted } = renderSidebar(ctx);
    await rowAction(user, "Safe", "Delete chat");
    await answerDelete(user, "Cancel");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(ctx.requests.some((r) => r.method === "DELETE")).toBe(false);
    expect(onDeleted).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: /^Safe/ })).toBeInTheDocument();
  });

  it("shows the retry toast when DELETE returns partial:true (ADR-074 best-effort purge)", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(C, { title: "Roof repair quote" })] }], (req) =>
      req.method === "DELETE" ? json(200, { deleted: false, conversation_id: C, partial: true }) : undefined,
    );
    renderSidebar(ctx);
    await rowAction(user, "Roof repair quote", "Delete chat");
    await answerDelete(user, "Delete chat");
    expect(await screen.findByText(/Deletion incomplete — some copies may remain\. Tap to retry\./)).toBeTruthy();
  });

  it("a failed DELETE keeps the row and shows the error", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Stuck" })] }], (req) =>
      req.method === "DELETE" ? json(500, { detail: "boom" }) : undefined,
    );
    const { onDeleted } = renderSidebar(ctx);
    await rowAction(user, "Stuck", "Delete chat");
    await answerDelete(user, "Delete chat");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Lumogis couldn't delete this chat.");
    expect(alert).not.toHaveTextContent("boom");
    expect(onDeleted).not.toHaveBeenCalled();
    const list = screen.getByTestId("conversation-sidebar");
    expect(within(list).getByRole("button", { name: /^Stuck/ })).toBeInTheDocument();
  });
});

describe("ConversationSidebar pins (LUM-1014)", () => {
  it("shows the Pinned section from the first page, and repeats nothing from the list", async () => {
    renderSidebar(
      setup([{ conversations: [row(B, { title: "Plain chat" })], pinned: [row(A, { title: "Kept chat", pinned: true })] }]),
    );
    const section = await screen.findByTestId("pinned-chats");
    expect(within(section).getByText("Pinned")).toBeInTheDocument();
    expect(within(section).getByText("Kept chat")).toBeInTheDocument();
    expect(screen.getAllByText("Plain chat")).toHaveLength(1);
  });

  it("Pin sends PUT {pinned:true}; Unpin sends {pinned:false}", async () => {
    const user = userEvent.setup();
    const ctx = setup(
      [{ conversations: [row(B, { title: "Plain chat" })], pinned: [row(A, { title: "Kept chat", pinned: true })] }],
      (req) => (req.method === "PUT" ? json(200, row(req.path.split("/").pop()!)) : undefined),
    );
    renderSidebar(ctx);
    await rowAction(user, "Plain chat", "Pin");
    await rowAction(user, "Kept chat", "Unpin");
    const puts = ctx.requests.filter((r) => r.method === "PUT").map((r) => r.body);
    expect(puts).toEqual([{ pinned: true }, { pinned: false }]);
  });

  it("offers no Pin on a household row or a summary-only row", async () => {
    renderSidebar(
      setup(
        [{ conversations: [row(B, { title: "Summary only", message_count: 0 })] }],
        undefined,
        [{ conversations: [row(A, { title: "Shared one", is_owner: false, scope: "shared" })] }],
      ),
    );
    await screen.findByText("Shared one");
    expect(screen.queryByRole("button", { name: "Actions for Shared one" })).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: "Actions for Summary only" }));
    expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /^Pin/ })).toBeNull();
  });

  it("a 409 too_many_pinned says why", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(B, { title: "Plain chat" })] }], (req) =>
      req.method === "PUT" ? json(409, { detail: { error: "too_many_pinned" } }) : undefined,
    );
    renderSidebar(ctx);
    await rowAction(user, "Plain chat", "Pin");
    expect(await screen.findByRole("alert")).toHaveTextContent("You can pin up to 50 chats. Unpin one first.");
  });
});

describe("ConversationSidebar archive", () => {
  /** The "mine" and archived lists as Core would answer them after each PUT. */
  function archiveSetup(initiallyArchived: string[], chats = [row(A, { title: "Roof" }), row(B, { title: "Garden" })]) {
    const archived = new Set(initiallyArchived);
    const ctx = setup([], (req) => {
      const query = new URLSearchParams(req.search);
      if (req.method === "PUT") {
        const id = req.path.split("/").pop()!;
        if (req.body?.archived === true) archived.add(id);
        else archived.delete(id);
        return json(200, row(id));
      }
      if (req.method !== "GET" || req.path !== "/api/v1/conversations") return undefined;
      if (query.get("section") === "household") return json(200, { conversations: [] });
      if (query.get("archived") === "true") {
        return json(200, {
          conversations: chats.filter((c) => archived.has(c.conversation_id)).map((c) => ({ ...c, archived: true })),
        });
      }
      return json(200, {
        conversations: chats.filter((c) => !archived.has(c.conversation_id)),
        has_archived: archived.size > 0,
      });
    });
    const puts = () => ctx.requests.filter((r) => r.method === "PUT").map((r) => r.body);
    const archivedGets = () => ctx.requests.filter((r) => r.search.includes("archived=true"));
    return { ...ctx, puts, archivedGets };
  }

  it("there is no Archived row, and no request for the archive, when nothing is archived", async () => {
    const ctx = archiveSetup([]);
    renderSidebar(ctx);
    await screen.findByText("Roof");
    expect(screen.queryByRole("button", { name: "Archived" })).toBeNull();
    expect(ctx.archivedGets()).toHaveLength(0);
  });

  it("Archived lists the chats, Back to chats returns, and focus follows", async () => {
    const user = userEvent.setup();
    renderSidebar(archiveSetup([A]));
    await user.click(await screen.findByRole("button", { name: "Archived" }));
    const back = screen.getByRole("button", { name: "Back to chats" });
    expect(back).toHaveFocus();
    expect(screen.getByRole("heading", { name: "Archived" })).toBeInTheDocument();
    expect(await screen.findByText("Roof")).toBeInTheDocument();
    expect(screen.queryByText("Garden")).toBeNull();
    expect(screen.queryByText("Today")).toBeNull();

    await user.click(back);
    expect(screen.getByRole("button", { name: "Archived" })).toHaveFocus();
    expect(screen.getByText("Garden")).toBeInTheDocument();
    expect(screen.queryByText("Roof")).toBeNull();
  });

  it("bringing back the last one says so; going back then focuses the list's heading", async () => {
    const user = userEvent.setup();
    const ctx = archiveSetup([A]);
    renderSidebar(ctx);
    await user.click(await screen.findByRole("button", { name: "Archived" }));
    await user.click(await screen.findByRole("button", { name: "Actions for Roof" }));
    expect(screen.queryByRole("menuitem", { name: /^(Pin|Unpin|Archive)$/ })).toBeNull();
    await user.click(await screen.findByRole("menuitem", { name: "Bring back" }));
    expect(await screen.findByText("No archived chats.")).toBeInTheDocument();
    expect(ctx.puts()).toEqual([{ archived: false }]);
    await user.click(screen.getByRole("button", { name: "Back to chats" }));
    expect(screen.getByRole("heading", { name: "Chats" })).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Archived" })).toBeNull();
    expect(screen.getByText("Roof")).toBeInTheDocument();
  });

  it("Archive from the row menu moves the chat under Archived", async () => {
    const user = userEvent.setup();
    const ctx = archiveSetup([]);
    renderSidebar(ctx);
    await rowAction(user, "Roof", "Archive");
    await user.click(await screen.findByRole("button", { name: "Archived" }));
    expect(await screen.findByText("Roof")).toBeInTheDocument();
    expect(ctx.puts()).toEqual([{ archived: true }]);
  });

  it("the phone sheet archives and brings back, closing itself", async () => {
    const user = userEvent.setup();
    const ctx = archiveSetup([]);
    renderSidebar(ctx);
    await user.click(await screen.findByRole("button", { name: "Chat options for Roof" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await user.click(await screen.findByRole("button", { name: "Archived" }));
    await user.click(await screen.findByRole("button", { name: "Chat options for Roof" }));
    const sheet = await screen.findByRole("dialog");
    expect(within(sheet).queryByRole("button", { name: /^(Pin|Unpin|Archive)$/ })).toBeNull();
    await user.click(within(sheet).getByRole("button", { name: "Bring back" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByText("No archived chats.")).toBeInTheDocument();
    expect(ctx.puts()).toEqual([{ archived: true }, { archived: false }]);
  });

  it("does not say there are no archived chats while a cached empty page is read again", async () => {
    const user = userEvent.setup();
    let answer: (res: Response) => void = () => undefined;
    const ctx = setup([{ conversations: [row(B, { title: "Garden" })], has_archived: true }], (req) =>
      req.search.includes("archived=true")
        ? new Promise<Response>((resolve) => {
            answer = resolve;
          })
        : undefined,
    );
    ctx.qc.setQueryData(archivedConversationListQueryKey, {
      pages: [{ conversations: [] }],
      pageParams: [undefined],
    });
    renderSidebar(ctx);
    await user.click(await screen.findByRole("button", { name: "Archived" }));
    expect(screen.queryByText("No archived chats.")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("Loading…");

    answer(json(200, { conversations: [row(A, { title: "Roof", archived: true })] }));
    expect(await screen.findByText("Roof")).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("says all chats are archived rather than 'you have none'", async () => {
    renderSidebar(archiveSetup([A], [row(A, { title: "Roof" })]));
    expect(await screen.findByText("All your chats are archived.")).toBeInTheDocument();
    expect(screen.queryByText(/Chats you start show up here/)).toBeNull();
  });

  it("offers no Archive on a household row or a summary-only row", async () => {
    renderSidebar(
      setup(
        [{ conversations: [row(B, { title: "Summary only", message_count: 0 })] }],
        undefined,
        [{ conversations: [row(A, { title: "Shared one", is_owner: false, scope: "shared" })] }],
      ),
    );
    await screen.findByText("Shared one");
    expect(screen.queryByRole("button", { name: "Actions for Shared one" })).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: "Actions for Summary only" }));
    expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Archive" })).toBeNull();
  });

  it("a failed archive says so and the chat stays", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(B, { title: "Plain chat" })] }], (req) =>
      req.method === "PUT" ? json(503, { detail: { error: "conversation_store_unavailable" } }) : undefined,
    );
    renderSidebar(ctx);
    await rowAction(user, "Plain chat", "Archive");
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not archive this chat. Try again.");
    expect(screen.getByText("Plain chat")).toBeInTheDocument();
  });

  it("an archived list that cannot be read says so in the archived view only", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(B, { title: "Plain chat" })], has_archived: true }], (req) =>
      req.search.includes("archived=true") ? json(503, { detail: { error: "store_unavailable" } }) : undefined,
    );
    renderSidebar(ctx);
    await user.click(await screen.findByRole("button", { name: "Archived" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/archived chats/);
    expect(screen.queryByText("No archived chats.")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Back to chats" }));
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

// LUM-1048 follow-up: on a touch screen a row has one "⋯" instead of four buttons. Which of
// the two shows is CSS (`pointer-coarse:`), which jsdom does not apply, so both are in the
// DOM here; that a phone sees only the "⋯" (and the title's width) is chat_drawer.spec's.
describe("ConversationSidebar Chat options sheet (touch screens)", () => {
  async function openOptions(user: ReturnType<typeof userEvent.setup>, title: string): Promise<HTMLElement> {
    await user.click(await screen.findByRole("button", { name: `Chat options for ${title}` }));
    return screen.findByRole("dialog", { name: title });
  }

  it("only your own chats have the button", async () => {
    renderSidebar(
      setup([{ conversations: [row(A, { title: "My roof chat" })] }], undefined, [
        { conversations: [row(B, { title: "Anna's roof chat", is_owner: false, scope: "shared" })] },
      ]),
    );
    expect(await screen.findByRole("button", { name: "Chat options for My roof chat" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Chat options for Anna's roof chat" })).toBeNull();
  });

  it("the sheet is titled with the chat and lists Share, Rename, Pin and Delete; no Pin on a summary-only chat", async () => {
    const user = userEvent.setup();
    renderSidebar(
      setup([{ conversations: [row(A, { title: "Roof quote" }), row(B, { title: "Summary only", message_count: 0 })] }]),
    );
    const sheet = await openOptions(user, "Roof quote");
    expect(within(sheet).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "Share with household",
      "Move to project…",
      "Rename",
      "Pin",
      "Archive",
      "Delete chat",
      "", // the sheet's Close
    ]);
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const other = await openOptions(user, "Summary only");
    expect(within(other).queryByRole("button", { name: "Pin" })).toBeNull();
  });

  it("Rename closes the sheet and opens the title box with focus; Enter saves", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Old name" })] }], (req) =>
      req.method === "PUT" ? json(200, row(A, { title: "New name" })) : undefined,
    );
    renderSidebar(ctx);
    const sheet = await openOptions(user, "Old name");
    await user.click(within(sheet).getByRole("button", { name: "Rename" }));
    const field = await screen.findByRole("textbox", { name: "Chat title" });
    await waitFor(() => expect(field).toHaveFocus());
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.clear(field);
    await user.type(field, "New name{Enter}");
    expect(ctx.requests.find((r) => r.method === "PUT")!.body).toEqual({ title: "New name" });
  });

  it("Pin and Unpin send the same PUT as the row buttons", async () => {
    const user = userEvent.setup();
    const ctx = setup(
      [{ conversations: [row(B, { title: "Plain chat" })], pinned: [row(A, { title: "Kept chat", pinned: true })] }],
      (req) => (req.method === "PUT" ? json(200, row(req.path.split("/").pop()!)) : undefined),
    );
    renderSidebar(ctx);
    await user.click(within(await openOptions(user, "Plain chat")).getByRole("button", { name: "Pin" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await user.click(within(await openOptions(user, "Kept chat")).getByRole("button", { name: "Unpin" }));
    await waitFor(() => expect(ctx.requests.filter((r) => r.method === "PUT")).toHaveLength(2));
    expect(ctx.requests.filter((r) => r.method === "PUT").map((r) => r.body)).toEqual([{ pinned: true }, { pinned: false }]);
  });

  it("Delete chat asks first, then deletes and tells the page", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Doomed" })] }], (req) =>
      req.method === "DELETE" ? json(200, { deleted: true, conversation_id: A, partial: false }) : undefined,
    );
    const { onDeleted } = renderSidebar(ctx, { activeId: A });
    await user.click(within(await openOptions(user, "Doomed")).getByRole("button", { name: "Delete chat" }));
    await answerDelete(user, "Delete chat");
    await waitFor(() => expect(onDeleted).toHaveBeenCalledWith(A));
    expect(ctx.requests.find((r) => r.method === "DELETE")!.path).toBe(`/api/v1/conversations/${A}`);
  });

  it("Share with household opens the Share layer for that chat", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Roof quote" })] }], (req) =>
      req.method === "GET" && req.path === `/api/v1/conversations/${A}`
        ? json(200, { ...row(A, { title: "Roof quote" }), is_owner: true, can_share: true, share_status: "personal", messages: [] })
        : undefined,
    );
    renderSidebar(ctx);
    await user.click(within(await openOptions(user, "Roof quote")).getByRole("button", { name: "Share with household" }));
    expect(await screen.findByRole("dialog", { name: "Share with household" })).toBeInTheDocument();
    await waitFor(() => expect(ctx.requests.some((r) => r.method === "GET" && r.path === `/api/v1/conversations/${A}`)).toBe(true));
  });
});

describe("subtitleFor (LUM-1048: no repeated titles)", () => {
  const base = { conversation_id: A, ended_at: "2026-12-04T10:00:00Z", scope: "personal", message_count: 2 };
  it("hides a summary equal to the title, or starting with it plus punctuation, or empty", () => {
    expect(subtitleFor({ ...base, title: "Roof quote", summary: "Roof quote" })).toBeNull();
    expect(subtitleFor({ ...base, title: "Roof quote", summary: "roof  quote." })).toBeNull();
    expect(subtitleFor({ ...base, title: "Roof quote", summary: "Roof quote… and the gutters" })).toBeNull();
    expect(subtitleFor({ ...base, title: "Roof quote", summary: "   " })).toBeNull();
  });
  it("a summary that only shares the title's first letters is shown (word boundary)", () => {
    expect(subtitleFor({ ...base, title: "Plan", summary: "Planning the garden" })).toBe("Planning the garden");
    expect(subtitleFor({ ...base, title: "Chat", summary: "Chatted about the holiday" })).toBe("Chatted about the holiday");
    expect(subtitleFor({ ...base, title: "Plan", summary: "Plan: tomatoes first" })).toBeNull();
  });

  it("shows a different summary", () => {
    expect(subtitleFor({ ...base, title: "Roof quote", summary: "2400 euros for the garage." })).toBe(
      "2400 euros for the garage.",
    );
  });
  it("another member's row says who shared it, then the summary; null shared_by is generic", () => {
    const shared = { ...base, scope: "shared", is_owner: false, title: "Holiday", summary: "Flights to Rome" };
    expect(subtitleFor({ ...shared, shared_by: "Anna" })).toBe("Shared by Anna · Flights to Rome");
    expect(subtitleFor({ ...shared, shared_by: null, summary: "Holiday." })).toBe("Shared with your household");
    expect(subtitleFor({ ...shared, scope: "system", shared_by: null })).toBe(
      "Shared with your household · Flights to Rome",
    );
  });
});

describe("ConversationSidebar sections (LUM-1048)", () => {
  it("own chats under the date groups, then 'Shared with the household' with Shared by Anna", async () => {
    renderSidebar(
      setup(
        [{ conversations: [row(A, { title: "My roof chat", summary: "My roof chat" })] }],
        undefined,
        [
          {
            conversations: [
              row(B, { title: "Holiday", is_owner: false, scope: "shared", share_status: "shared", shared_by: "Anna" }),
              row(C, { title: "Recipes", is_owner: false, scope: "system", share_status: "shared", shared_by: null }),
            ],
          },
        ],
      ),
    );
    const section = await screen.findByTestId("household-chats");
    expect(within(section).getByRole("heading", { name: "Shared with the household" })).toBeInTheDocument();
    expect(within(section).getByText("Shared by Anna")).toBeInTheDocument();
    expect(within(section).getByText("Shared with your household")).toBeInTheDocument();
    // The own row whose summary repeats its title has one line.
    expect(screen.getByRole("button", { name: /^My roof chat/ })).toHaveTextContent(/^My roof chat$/);
    // Kind icons.
    const own = screen.getByRole("button", { name: /^My roof chat/ });
    expect(own.querySelector("[data-kind=own]")).not.toBeNull();
    expect(within(section).getByRole("button", { name: /^Holiday/ }).querySelector("[data-kind=household]")).not.toBeNull();
    // The section follows the date groups.
    const today = screen.getByText("Today");
    expect(today.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("the household section is absent when it is loaded and empty", async () => {
    renderSidebar(setup([{ conversations: [row(A)] }]));
    await screen.findByRole("button", { name: /^Chat 1/ });
    expect(screen.queryByTestId("household-chats")).toBeNull();
    expect(screen.queryByText("Shared with the household")).toBeNull();
  });

  it("each section's Show more reads only its own section", async () => {
    const user = userEvent.setup();
    const ctx = setup(
      [{ conversations: [row(A)], next_cursor: null }],
      undefined,
      [
        { conversations: [row(B, { is_owner: false, scope: "shared" })], next_cursor: "h-1" },
        { conversations: [row(C, { is_owner: false, scope: "shared" })], next_cursor: null },
      ],
    );
    renderSidebar(ctx);
    const section = await screen.findByTestId("household-chats");
    await user.click(within(section).getByRole("button", { name: "Show more" }));
    expect(await within(section).findByRole("button", { name: /^Chat 3/ })).toBeInTheDocument();
    const lists = ctx.requests.filter((r) => r.path === "/api/v1/conversations");
    expect(lists.filter((r) => r.search.includes("cursor=h-1"))).toHaveLength(1);
    expect(lists.find((r) => r.search.includes("cursor=h-1"))!.search).toContain("section=household");
    expect(lists.filter((r) => r.search.includes("section=mine"))).toHaveLength(1);
  });

  it("an own shared chat keeps its Shared badge; a household row never shows it", async () => {
    renderSidebar(
      setup(
        [{ conversations: [row(A, { title: "Mine", share_status: "shared" })] }],
        undefined,
        [{ conversations: [row(B, { title: "Theirs", is_owner: false, scope: "shared", share_status: "shared" })] }],
      ),
    );
    expect(await screen.findByTestId(`conversation-list-shared-badge-${A}`)).toBeInTheDocument();
    await screen.findByTestId("household-chats");
    expect(screen.queryByTestId(`conversation-list-shared-badge-${B}`)).toBeNull();
  });

  it("an error in the household list shows in that section only; own chats still render", async () => {
    const ctx = setup([{ conversations: [row(A, { title: "Still here" })] }], (req) =>
      req.path === "/api/v1/conversations" && req.search.includes("section=household")
        ? json(500, { detail: "boom" })
        : undefined,
    );
    renderSidebar(ctx);
    expect(await screen.findByRole("button", { name: /^Still here/ })).toBeInTheDocument();
    const section = await screen.findByTestId("household-chats");
    expect(within(section).getByRole("alert")).toBeInTheDocument();
  });
});

describe("ChatListPanel (LUM-1048)", () => {
  function renderPanel(variant: "sidebar" | "drawer") {
    const ctx = setup([{ conversations: [row(A)] }]);
    const handlers = {
      onNewChat: vi.fn(),
      onTemporaryChat: vi.fn(),
      onSearchChange: vi.fn(),
      onAccount: vi.fn(),
      onOpen: vi.fn(),
    };
    const panel = (
      <ChatListPanel variant={variant} client={ctx.client} accountLabel="Anna" search={null} {...handlers} />
    );
    render(
      <QueryClientProvider client={ctx.qc}>
        {variant === "drawer" ? (
          <Sheet open>
            <SheetContent side="left">
              <SheetTitle>Chats</SheetTitle>
              {panel}
            </SheetContent>
          </Sheet>
        ) : (
          panel
        )}
      </QueryClientProvider>,
    );
    return handlers;
  }

  it("drawer: Temporary chat above the list, a footer with Your account and the New chat pill, Search on the right", async () => {
    const user = userEvent.setup();
    const h = renderPanel("drawer");
    const temp = await screen.findByRole("button", { name: "Temporary chat" });
    const list = await screen.findByTestId("conversation-sidebar");
    expect(temp.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const account = screen.getByRole("link", { name: "Your account" });
    expect(account).toHaveAttribute("href", "/settings/profile");
    const pill = screen.getByRole("button", { name: "New chat" });
    expect(pill.className).toMatch(/rounded-full/);
    expect(list.compareDocumentPosition(pill) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Search chats" }));
    expect(h.onSearchChange).toHaveBeenCalledWith("");
    await user.click(account);
    expect(h.onAccount).toHaveBeenCalled();
    await user.click(pill);
    expect(h.onNewChat).toHaveBeenCalled();
  });

  it("sidebar: the New chat pill comes first, then Temporary chat, then the list; a Search chats button beside it, no avatar", async () => {
    renderPanel("sidebar");
    const pill = await screen.findByRole("button", { name: "New chat" });
    const temp = screen.getByRole("button", { name: "Temporary chat" });
    expect(pill.compareDocumentPosition(temp) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole("button", { name: "Search chats" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Your account" })).toBeNull();
  });
});

describe("ChatListPanel search (LUM-1049, W8)", () => {
  function Panel({ variant }: { variant: "sidebar" | "drawer" }) {
    const [search, setSearch] = useState<string | null>(null);
    return (
      <ChatListPanel
        variant={variant}
        client={ctx.client}
        accountLabel="Anna"
        search={search}
        onSearchChange={setSearch}
        onNewChat={vi.fn()}
        onTemporaryChat={vi.fn()}
        onOpen={vi.fn()}
        onOpenResult={onOpenResult}
      />
    );
  }
  let ctx: ReturnType<typeof setup>;
  let onOpenResult = vi.fn<(hit: ConversationSearchHit) => void>();

  function mount(variant: "sidebar" | "drawer") {
    onOpenResult = vi.fn<(hit: ConversationSearchHit) => void>();
    ctx = setup([{ conversations: [row(A)] }], (req) =>
      req.path === "/api/v1/conversations/search"
        ? json(200, {
            results: [
              {
                ...row(B, { title: "Roof quote" }),
                is_owner: true,
                share_status: "personal",
                match: { field: "message", message_id: "m-1", role: "assistant", snippet: "the roofer said", highlights: [{ start: 4, end: 10 }], in_other_version: false },
              },
            ],
            next_cursor: null,
          })
        : undefined,
    );
    const tree = (
      <QueryClientProvider client={ctx.qc}>
        {variant === "drawer" ? (
          <Sheet open>
            <SheetContent side="left">
              <SheetTitle>Chats</SheetTitle>
              <Panel variant="drawer" />
            </SheetContent>
          </Sheet>
        ) : (
          <Panel variant="sidebar" />
        )}
      </QueryClientProvider>
    );
    return render(tree);
  }

  for (const variant of ["drawer", "sidebar"] as const) {
    it(`${variant}: the Search chats button opens the field, typing shows results instead of the list, Escape clears then closes`, async () => {
      const user = userEvent.setup();
      mount(variant);
      await screen.findByRole("button", { name: /^Chat 1/ });
      const toggle = screen.getByRole("button", { name: "Search chats" });
      expect(toggle).toHaveAttribute("aria-pressed", "false");
      await user.click(toggle);
      const field = await screen.findByRole("searchbox", { name: "Words to find in your chats" });
      expect(field).toHaveFocus();
      expect(screen.getByRole("button", { name: "Search chats" })).toHaveAttribute("aria-pressed", "true");
      await user.type(field, "roofer");
      expect(await screen.findByRole("list", { name: "Matching chats" })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Temporary chat" })).toBeNull();
      expect(screen.queryByTestId("conversation-sidebar")).toBeNull();
      await user.click(screen.getByRole("button", { name: /Roof quote/ }));
      expect(onOpenResult).toHaveBeenCalledWith(expect.objectContaining({ conversation_id: B }));
      await user.keyboard("{Escape}"); // focus is on the result button now: the field is untouched
      await user.click(field);
      await user.keyboard("{Escape}");
      expect(field).toHaveValue("");
      expect(await screen.findByRole("button", { name: "Temporary chat" })).toBeInTheDocument();
      await user.keyboard("{Escape}");
      expect(screen.queryByRole("searchbox", { name: "Words to find in your chats" })).toBeNull();
      expect(screen.getByRole("button", { name: /^Chat 1/ })).toBeInTheDocument();
    });
  }

  it("Escape in the field is not passed on, so the drawer stays open", async () => {
    const user = userEvent.setup();
    mount("drawer");
    await user.click(await screen.findByRole("button", { name: "Search chats" }));
    const field = await screen.findByRole("searchbox", { name: "Words to find in your chats" });
    await user.type(field, "x");
    await user.keyboard("{Escape}");
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { name: "Chats" })).toBeInTheDocument();
  });

  it("one letter shows the hint and sends no search; Close search closes the field", async () => {
    const user = userEvent.setup();
    mount("sidebar");
    await user.click(await screen.findByRole("button", { name: "Search chats" }));
    await user.type(await screen.findByRole("searchbox", { name: "Words to find in your chats" }), "r");
    expect(screen.getByText("Type at least 2 letters.")).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 300));
    expect(ctx.requests.some((r) => r.path.endsWith("/search"))).toBe(false);
    await user.click(screen.getByRole("button", { name: "Close search" }));
    expect(screen.queryByRole("searchbox")).toBeNull();
  });

  // VERIFY-PLAN: added — the hint read the debounced words and flashed while typing "roof".
  it("two or more letters never show the short-word hint, even before the debounce settles", async () => {
    const user = userEvent.setup();
    mount("sidebar");
    await user.click(await screen.findByRole("button", { name: "Search chats" }));
    await user.type(await screen.findByRole("searchbox", { name: "Words to find in your chats" }), "roof");
    expect(screen.queryByText("Type at least 2 letters.")).toBeNull();
  });
});
