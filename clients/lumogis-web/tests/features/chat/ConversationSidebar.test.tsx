// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis
//
// Vitest unit — the chat list on saved chats (LUM-994): list, "Show more", the open
// row, inline rename (optimistic, rolled back on failure), Delete, and who may do
// what. Newest-first ordering and paging boundaries are Core's (pytest); the page
// only renders the order it is given.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { ConversationSidebar } from "../../../src/features/chat/ConversationSidebar";
import { groupConversationByEndedAt } from "../../../src/features/chat/conversationGroups";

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
 * An ApiClient on a scripted network; `handler` answers the non-list routes, `pages` the list.
 * Like Core, the list stops showing a chat once a DELETE for it succeeded and shows the
 * title a PUT gave it, so a refetch after an action does not undo it.
 */
function setup(pages: unknown[], handler: Handler = () => undefined) {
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
      const page = pages[Math.min(url.searchParams.has("cursor") ? 1 : 0, pages.length - 1)] as {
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
    expect(ctx.requests.filter((r) => r.path === "/api/v1/conversations")[1]!.search).toContain("cursor=cur-1");
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("offers Rename, Share and Delete only on chats you own (a household-shared row is read-only)", async () => {
    const mine = row(A, { title: "My roof chat" });
    const shared = row(B, { title: "Anna's roof chat", is_owner: false, share_status: "shared" });
    renderSidebar(setup([{ conversations: [mine, shared] }]));
    expect(await screen.findByRole("button", { name: "Delete My roof chat" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Share My roof chat" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rename My roof chat" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete Anna's roof chat" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Share Anna's roof chat" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Rename Anna's roof chat" })).toBeNull();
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
    await user.click(await screen.findByRole("button", { name: "Rename Old name" }));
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
    await user.click(await screen.findByRole("button", { name: "Rename Keep me" }));
    await user.type(screen.getByRole("textbox", { name: "Chat title" }), " changed");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("textbox", { name: "Chat title" })).toBeNull();
    expect(screen.getByRole("button", { name: /^Keep me/ })).toHaveTextContent(/^Keep me$/);
    expect(ctx.requests.some((r) => r.method === "PUT")).toBe(false);
  });

  it("an empty or unchanged title is not sent", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Same" })] }]);
    renderSidebar(ctx);
    await user.click(await screen.findByRole("button", { name: "Rename Same" }));
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("button", { name: "Rename Same" }));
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
    await user.click(await screen.findByRole("button", { name: "Rename Old name" }));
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
  expect(dialog).toHaveTextContent("It is deleted for good, with its messages.");
  await user.click(within(dialog).getByRole("button", { name: button }));
}

describe("ConversationSidebar delete", () => {
  it("removes the row, calls DELETE, and tells the page which chat went", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Doomed" }), row(B, { title: "Stays" })] }], (req) =>
      req.method === "DELETE" ? json(200, { deleted: true, conversation_id: A, partial: false }) : undefined,
    );
    const { onDeleted } = renderSidebar(ctx, { activeId: A });
    await user.click(await screen.findByRole("button", { name: "Delete Doomed" }));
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
    await user.click(await screen.findByRole("button", { name: "Delete Safe" }));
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
    await user.click(await screen.findByRole("button", { name: "Delete Roof repair quote" }));
    await answerDelete(user, "Delete chat");
    expect(await screen.findByText(/Deletion incomplete — some copies may remain\. Tap to retry\./)).toBeTruthy();
  });

  it("a failed DELETE keeps the row and shows the error", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(A, { title: "Stuck" })] }], (req) =>
      req.method === "DELETE" ? json(500, { detail: "boom" }) : undefined,
    );
    const { onDeleted } = renderSidebar(ctx);
    await user.click(await screen.findByRole("button", { name: "Delete Stuck" }));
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
    await user.click(await screen.findByRole("button", { name: "Pin Plain chat" }));
    await user.click(await screen.findByRole("button", { name: "Unpin Kept chat" }));
    const puts = ctx.requests.filter((r) => r.method === "PUT").map((r) => r.body);
    expect(puts).toEqual([{ pinned: true }, { pinned: false }]);
  });

  it("offers no Pin on a household row or a summary-only row", async () => {
    renderSidebar(
      setup([
        {
          conversations: [
            row(A, { title: "Shared one", is_owner: false, scope: "shared" }),
            row(B, { title: "Summary only", message_count: 0 }),
          ],
        },
      ]),
    );
    await screen.findByText("Shared one");
    expect(screen.queryByRole("button", { name: /^Pin / })).toBeNull();
  });

  it("a 409 too_many_pinned says why", async () => {
    const user = userEvent.setup();
    const ctx = setup([{ conversations: [row(B, { title: "Plain chat" })] }], (req) =>
      req.method === "PUT" ? json(409, { detail: { error: "too_many_pinned" } }) : undefined,
    );
    renderSidebar(ctx);
    await user.click(await screen.findByRole("button", { name: "Pin Plain chat" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("You can pin up to 50 chats. Unpin one first.");
  });
});
