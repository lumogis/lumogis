// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1143 — the reminder card in chat: it stays when the answer is read back as saved, one
// reminder however often the button is pressed, and nothing that asks a model is offered.
// What a sentence reads as and what Core refuses are tested in the orchestrator.

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { Link, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ChatPage } from "../../../src/features/chat/ChatPage";
import { setLastOpenConversationId } from "../../../src/features/chat/useConversations";
import { FakeChatCore, json, savedMessage } from "../../helpers/fakeChatCore";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { SidebarSlotHarness } from "../../helpers/sidebarSlotHarness";
import { reminder } from "../reminders/fakeReminders";

vi.mock("../../../src/features/setup/useModelDownload", () => ({ useModelDownload: () => null }));

const CHAT_ID = "11111111-1111-4111-8111-111111111111";
const OTHER_ID = "22222222-2222-4222-8222-222222222222";
const CARD = {
  kind: "draft",
  id: "33333333-3333-4333-8333-333333333333",
  text: "Call the plumber",
  date: "2027-01-01",
  time: "09:00",
  repeat: "none",
  every: 1,
  weekdays: [],
  timezone: "Pacific/Auckland",
  when: "Friday 1 January, 9:00 am, once",
  unsure: false,
};
const ROUTE = { path: "local", auto: true, model: "Lumogis", reasons: ["local_first"], kept_local_sent: false } as const;
const ANSWER = "I can remind you. Nothing is set until you press Set reminder below.";

function coreAnswering(card: Record<string, unknown> = CARD): FakeChatCore {
  const core = new FakeChatCore();
  core.answer = { chunks: [ANSWER], reminder: card, route: { ...ROUTE, reasons: [...ROUTE.reasons] }, streamModel: "Lumogis", model: "Lumogis" };
  core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Earlier"), savedMessage(2, "assistant", "Reply")] });
  core.addChat(OTHER_ID, { messages: [savedMessage(1, "user", "Elsewhere"), savedMessage(2, "assistant", "Other reply")] });
  return core;
}

function open(core: FakeChatCore, path = `/chat/${CHAT_ID}`) {
  const creates: Array<Record<string, unknown>> = [];
  const followUps: string[] = [];
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = new URL(String(input), "http://x");
    const p = url.pathname;
    const user = { id: "u1", email: "alice@home.lan", role: "user" };
    if (p.includes("/auth/refresh")) return json(200, { access_token: "ax", token_type: "bearer", expires_in: 900, user });
    if (p.includes("/auth/me")) return json(200, user);
    if (p === "/api/v1/me/reminders") {
      if (init?.method !== "POST") return json(200, { due: [], coming_up: [reminder()], paused: [], can_ring: true });
      creates.push(JSON.parse(String(init.body)) as Record<string, unknown>);
      return json(creates.length === 1 ? 201 : 200, reminder({ when: CARD.when }));
    }
    if (p === "/api/v1/models")
      return json(200, {
        models: [{ id: "auto", label: "Auto", is_local: true, enabled: true, provider: "ollama" }],
        auto_can_go_online: true,
      });
    if (p.includes("/api/v1/me/wow-state"))
      return json(200, { entities_ready: false, top_entities: [], wow_dismissed_at: null, onboarding_completed_at: "2026-01-01T00:00:00Z" });
    if (p === "/api/v1/chat/followups") {
      followUps.push(p);
      return json(200, { suggestions: [], skipped: null });
    }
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
        <Link to={`/chat/${OTHER_ID}`}>go elsewhere</Link>
        <Link to={`/chat/${CHAT_ID}`}>go back</Link>
      </SidebarSlotHarness>
    </AuthProvider>,
    { initialEntries: [path] },
  );
  return { creates, followUps };
}

async function ask(user: ReturnType<typeof userEvent.setup>): Promise<HTMLElement> {
  await user.type(await screen.findByLabelText(/^message$/i), "Remind me on Friday at 9 to call the plumber");
  await user.click(screen.getByRole("button", { name: /^send/i }));
  return screen.findByTestId("reminder-card");
}

beforeEach(async () => {
  seedSignedInDevice("u1");
  globalThis.sessionStorage.clear();
  setLastOpenConversationId(null);
  await clear();
});
afterEach(() => vi.restoreAllMocks());

describe("ChatPage — the reminder card", () => {
  it("survives the switch to the saved copy and saves one reminder in the zone it was read in", async () => {
    const core = coreAnswering();
    const user = userEvent.setup();
    const { creates, followUps } = open(core);
    await screen.findByText("Reply");
    await ask(user);
    // The saved copy has replaced the turn once the chat was read again.
    await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(1));
    const card = screen.getByTestId("reminder-card");
    expect(creates).toEqual([]); // nothing is saved before the button
    await user.click(within(card).getByRole("button", { name: "Set reminder" }));
    expect(await within(card).findByText(/^Set\. Friday 1 January/)).toBeInTheDocument();
    expect(within(card).getByRole("link", { name: "Reminders" })).toHaveAttribute("href", "/reminders");
    expect(creates[0]).toMatchObject({ id: CARD.id, text: "Call the plumber", time: "09:00", timezone: "Pacific/Auckland" });
    expect(screen.queryByRole("button", { name: /ask online/i })).not.toBeInTheDocument();
    expect(followUps).toEqual([]);

    // Another chat and back: the card is still there, and it sends the same id.
    await user.click(screen.getByRole("link", { name: "go elsewhere" }));
    await screen.findByText("Other reply");
    expect(screen.queryByTestId("reminder-card")).not.toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "go back" }));
    const again = await screen.findByTestId("reminder-card");
    await user.click(within(again).getByRole("button", { name: "Set reminder" }));
    await within(again).findByText(/^Set\./);
    expect(creates.map((c) => c.id)).toEqual([CARD.id, CARD.id]);
  });

  it("shows in a temporary chat", async () => {
    const user = userEvent.setup();
    open(coreAnswering(), "/chat/temporary");
    await screen.findByTestId("temporary-chat-banner");
    const card = await ask(user);
    expect(within(card).getByRole("button", { name: "Set reminder" })).toBeInTheDocument();
  });

  it("lists the reminders with their actions", async () => {
    const user = userEvent.setup();
    open(coreAnswering({ kind: "list" }));
    await screen.findByText("Reply");
    const card = await ask(user);
    expect(await within(card).findByText("Call the plumber")).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "More actions for Call the plumber" })).toBeInTheDocument();
  });
});
