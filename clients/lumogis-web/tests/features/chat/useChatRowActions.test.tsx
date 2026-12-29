// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import {
  TOO_MANY_PINNED_COPY,
  useChatRowActions,
  type ChatRowActions,
} from "../../../src/features/chat/useChatRowActions";
import {
  archivedConversationListQueryKey,
  conversationDetailQueryKey,
  conversationListQueryKey,
} from "../../../src/features/chat/useConversations";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function setup(fetchImpl: (url: string, init?: RequestInit) => Response, onDeleted = vi.fn()) {
  const client = new ApiClient({
    tokens: new AccessTokenStore(),
    fetchImpl: ((u: RequestInfo, i?: RequestInit) => Promise.resolve(fetchImpl(String(u), i))) as typeof fetch,
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  let actions!: ChatRowActions;
  function Probe(): ReactNode {
    actions = useChatRowActions({ client, onDeleted });
    return <div>{actions.dialog}</div>;
  }
  render(
    <QueryClientProvider client={qc}>
      <Probe />
    </QueryClientProvider>,
  );
  return { qc, onDeleted, actions: () => actions };
}

describe("useChatRowActions", () => {
  it("remove shows the confirm dialog the consumer renders, then deletes and calls onDeleted", async () => {
    const user = userEvent.setup();
    const { actions, onDeleted } = setup((_url, init) =>
      init?.method === "DELETE" ? jsonResponse(200, { deleted: true, conversation_id: "c1", partial: false }) : jsonResponse(200, {}),
    );
    let done: Promise<boolean> | undefined;
    act(() => {
      done = actions().remove("c1");
    });
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Delete this chat?");
    await user.click(screen.getByRole("button", { name: "Delete chat" }));
    await expect(done).resolves.toBe(true);
    expect(onDeleted).toHaveBeenCalledWith("c1");
  });

  it("a delete that deleted nothing keeps the chat in the list and says so", async () => {
    const user = userEvent.setup();
    const { qc, actions, onDeleted } = setup(() =>
      jsonResponse(503, { detail: { error: "conversation_delete_unavailable" } }),
    );
    const list = { pages: [{ conversations: [{ conversation_id: "c1" }], pinned: [] }], pageParams: [undefined] };
    qc.setQueryData(conversationListQueryKey, list);
    let done: Promise<boolean> | undefined;
    act(() => {
      done = actions().remove("c1");
    });
    await user.click(await screen.findByRole("button", { name: "Delete chat" }));
    await expect(done).resolves.toBe(false);
    await waitFor(() => expect(actions().actionError?.message).toContain("couldn't delete this chat"));
    expect(qc.getQueryData(conversationListQueryKey)).toEqual(list);
    expect(onDeleted).not.toHaveBeenCalled();
  });

  it("a refused confirmation deletes nothing", async () => {
    const user = userEvent.setup();
    const calls: string[] = [];
    const { actions, onDeleted } = setup((url, init) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      return jsonResponse(200, {});
    });
    let done: Promise<boolean> | undefined;
    act(() => {
      done = actions().remove("c1");
    });
    await user.click(await screen.findByRole("button", { name: "Cancel" }));
    await expect(done).resolves.toBe(false);
    expect(onDeleted).not.toHaveBeenCalled();
    expect(calls.some((c) => c.startsWith("DELETE"))).toBe(false);
  });

  it("pin 409 says too many pinned", async () => {
    const { actions } = setup(() => jsonResponse(409, { detail: { error: "too_many_pinned" } }));
    act(() => actions().togglePin("c1", true));
    await waitFor(() => expect(actions().actionError?.message).toBe(TOO_MANY_PINNED_COPY));
  });

  it("rename patches the list and the detail title, and restores both on error", async () => {
    let fail = true;
    const { qc, actions } = setup(() => (fail ? jsonResponse(500, { detail: "boom" }) : jsonResponse(200, {})));
    const row = { conversation_id: "c1", title: "Old" };
    qc.setQueryData(conversationListQueryKey, { pages: [{ conversations: [row], pinned: [] }], pageParams: [undefined] });
    qc.setQueryData(conversationDetailQueryKey("c1"), { conversation_id: "c1", title: "Old", messages: [] });
    act(() => actions().rename("c1", "New"));
    await waitFor(() => expect(actions().actionError).not.toBeNull());
    expect((qc.getQueryData(conversationDetailQueryKey("c1")) as { title: string }).title).toBe("Old");
    const list = qc.getQueryData(conversationListQueryKey) as { pages: Array<{ conversations: Array<{ title: string }> }> };
    expect(list.pages[0]!.conversations[0]!.title).toBe("Old");
    fail = false;
  });

  it("a deleted chat leaves the list and the archived list; a rename reaches both", async () => {
    const user = userEvent.setup();
    const { qc, actions } = setup((_url, init) =>
      init?.method === "DELETE" ? jsonResponse(200, { deleted: true, conversation_id: "c1", partial: false }) : jsonResponse(200, {}),
    );
    const list = () => ({ pages: [{ conversations: [{ conversation_id: "c1", title: "Old" }], pinned: [] }], pageParams: [undefined] });
    const titles = (key: readonly unknown[]) =>
      (qc.getQueryData(key) as ReturnType<typeof list>).pages[0]!.conversations.map((c) => c.title);
    const keys = [conversationListQueryKey, archivedConversationListQueryKey];
    for (const key of keys) qc.setQueryData(key, list());

    act(() => actions().rename("c1", "New"));
    await waitFor(() => expect(keys.map(titles)).toEqual([["New"], ["New"]]));

    let done: Promise<boolean> | undefined;
    act(() => {
      done = actions().remove("c1");
    });
    await user.click(await screen.findByRole("button", { name: "Delete chat" }));
    await done;
    expect(keys.map(titles)).toEqual([[], []]);
  });

  it("archive and bring back say what happened; a failed bring back says so", async () => {
    const said = vi.spyOn(toast, "success");
    let status = 200;
    const { actions } = setup(() => jsonResponse(status, {}));
    act(() => actions().toggleArchive("c1", true));
    await waitFor(() => expect(said).toHaveBeenCalledWith("Chat archived. You find it under Archived."));
    act(() => actions().toggleArchive("c1", false));
    await waitFor(() => expect(said).toHaveBeenCalledWith("Chat is back in your list."));
    status = 503;
    act(() => actions().toggleArchive("c1", false));
    await waitFor(() => expect(actions().actionError?.message).toBe("Could not bring this chat back. Try again."));
    expect(said).toHaveBeenCalledTimes(2);
  });
});
