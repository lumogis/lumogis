// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1212 — the card under a prepared answer in the chat page: from the stream, from the
// saved copy, in a temporary chat, and gone after No. The card itself: ProposalCard.test.tsx.

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ChatPage } from "../../../src/features/chat/ChatPage";
import { setLastOpenConversationId } from "../../../src/features/chat/useConversations";
import type { ChatProposal } from "../../../src/api/chat";
import { FakeChatCore, json, savedMessage } from "../../helpers/fakeChatCore";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { SidebarSlotHarness } from "../../helpers/sidebarSlotHarness";

vi.mock("../../../src/features/setup/useModelDownload", () => ({ useModelDownload: () => null }));

const CHAT_ID = "11111111-1111-4111-8111-111111111111";
const PROPOSAL: ChatProposal = {
  kind: "list",
  source: { kind: "document", title: "Ricotta pancakes", document_id: 8 },
  state: "open",
  list_id: "todo.shopping",
  lists: [{ id: "todo.shopping", name: "Shopping" }],
  items: ["ricotta"],
  left_out: [],
};
const ANSWER = "I found 1 thing for Shopping. Nothing is added until you press the button below.";

function coreAnswering(): FakeChatCore {
  const core = new FakeChatCore();
  core.answer = { chunks: [ANSWER], proposal: PROPOSAL, streamModel: "Lumogis", model: "Lumogis" };
  core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Earlier"), savedMessage(2, "assistant", "Reply")] });
  return core;
}

function open(core: FakeChatCore, path = `/chat/${CHAT_ID}`) {
  const states: unknown[] = [];
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = new URL(String(input), "http://x");
    const p = url.pathname;
    const user = { id: "u1", email: "alice@home.lan", role: "user" };
    if (p.includes("/auth/refresh")) return json(200, { access_token: "ax", token_type: "bearer", expires_in: 900, user });
    if (p.includes("/auth/me")) return json(200, user);
    if (p.endsWith("/proposal")) {
      const body = JSON.parse(String(init?.body)) as { state: "declined" };
      states.push(body.state);
      // As Core does: a No empties the column.
      for (const m of core.chats.get(CHAT_ID)!.messages) if (body.state === "declined") m.proposal = null;
      return json(200, body);
    }
    if (p === "/api/v1/models")
      return json(200, {
        models: [{ id: "auto", label: "Auto", is_local: true, enabled: true, provider: "ollama" }],
        auto_can_go_online: true,
      });
    if (p.includes("/api/v1/me/wow-state"))
      return json(200, { entities_ready: false, top_entities: [], wow_dismissed_at: null, onboarding_completed_at: "2026-01-01T00:00:00Z" });
    if (p === "/api/v1/chat/followups") return json(200, { suggestions: [], skipped: null });
    if (p === "/api/v1/documents") return json(200, { documents: [] });
    if (p === "/api/v1/projects") return json(200, { projects: [] });
    return core.handle(url, init) ?? json(404, {});
  });
  renderWithRouter(
    <AuthProvider client={new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch })} tokens={tokens}>
      <SidebarSlotHarness>
        <Routes>
          <Route path="/chat/temporary" element={<ChatPage key="temporary" temporary />} />
          <Route path="/chat/:conversationId?" element={<ChatPage key="saved" />} />
        </Routes>
      </SidebarSlotHarness>
    </AuthProvider>,
    { initialEntries: [path] },
  );
  return { states };
}

async function ask(user: ReturnType<typeof userEvent.setup>): Promise<HTMLElement> {
  await user.type(await screen.findByLabelText(/^message$/i), "Put the pancake ingredients on the shopping list");
  await user.click(screen.getByRole("button", { name: /^send/i }));
  return screen.findByTestId("proposal-list");
}

beforeEach(async () => {
  seedSignedInDevice("u1");
  globalThis.sessionStorage.clear();
  setLastOpenConversationId(null);
  await clear();
});
afterEach(() => vi.restoreAllMocks());

describe("ChatPage — the prepared card", () => {
  it("comes with the stream, stays on the saved copy and is gone for good after No", async () => {
    const core = coreAnswering();
    const user = userEvent.setup();
    const { states } = open(core);
    await screen.findByText("Reply");
    await ask(user);
    await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(1));
    await user.click(within(screen.getByTestId("proposal-list")).getByRole("button", { name: "No" }));
    expect(screen.queryByTestId("proposal-list")).not.toBeInTheDocument();
    await waitFor(() => expect(states).toEqual(["declined"]));
    expect(screen.getByText(ANSWER)).toBeInTheDocument();
  });

  it("is drawn from a saved message after a reload", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [savedMessage(1, "user", "Pancakes"), savedMessage(2, "assistant", ANSWER, { proposal: PROPOSAL })],
    });
    open(core);
    expect(await screen.findByTestId("proposal-list")).toBeInTheDocument();
  });

  it("shows in a temporary chat, and No there calls no state route", async () => {
    const user = userEvent.setup();
    const { states } = open(coreAnswering(), "/chat/temporary");
    await screen.findByTestId("temporary-chat-banner");
    const card = await ask(user);
    await user.click(within(card).getByRole("button", { name: "No" }));
    expect(screen.queryByTestId("proposal-list")).not.toBeInTheDocument();
    expect(states).toEqual([]);
  });
});
