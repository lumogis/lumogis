// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1211 — a marketplace search asked for in chat, through the real ChatPage: the line under the
// answer with Stop, the chat read every 5 seconds while a search is there and not otherwise, the
// final text, and a chat with a cleaned model that sends such a question the ordinary way. Core is
// played by `FakeChatCore`; what Core recognises and writes is proven in pytest.

import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import type { ActiveSearch } from "../../../src/api/conversations";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ChatPage } from "../../../src/features/chat/ChatPage";
import { setLastOpenConversationId } from "../../../src/features/chat/useConversations";
import { FakeChatCore, json, savedMessage } from "../../helpers/fakeChatCore";
import { FakeCleanedCore } from "../../helpers/fakeCleanedCore";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { SidebarSlotHarness } from "../../helpers/sidebarSlotHarness";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const CHAT = "11111111-1111-4111-8111-111111111111";
const SEARCH = "0b9f6f0e-0000-4000-8000-000000001211";
const ASKING = "I'm asking the browser on your computer.";
const QUESTION = "check prices for a DJI drone on Marketplace";
const model = (id: string, label: string, over: object) => ({ id, label, is_local: false, enabled: true, provider: "x", accepts_images: true, ...over });
const MODELS = {
  models: [model("auto", "Auto", { provider: "lumogis" }), model("llama", "Llama", { is_local: true }), model("claude", "Claude", { enabled: false, disabled_reason: "privacy_mode" })],
  default_model_id: "auto",
  auto_can_go_online: false,
  cleaned_models: ["claude"],
};

let chats: FakeChatCore;
let cleaned: FakeCleanedCore;
let stopped: string[];
let stopStatus: number;

beforeEach(async () => {
  seedSignedInDevice("u1");
  globalThis.sessionStorage.clear();
  setLastOpenConversationId(null);
  await clear();
  chats = new FakeChatCore();
  chats.answer = { chunks: [ASKING], model: "Lumogis" };
  cleaned = new FakeCleanedCore(chats);
  stopped = [];
  stopStatus = 204;
});
afterEach(() => vi.useRealTimers());

async function api(input: RequestInfo, init?: RequestInit): Promise<Response> {
  const url = new URL(String(input), "http://x");
  const path = url.pathname;
  const user = { id: "u1", email: "a@b.c", role: "user" };
  if (path.includes("/auth/refresh")) return json(200, { access_token: "a", token_type: "bearer", expires_in: 900, user });
  if (path.includes("/auth/me")) return json(200, user);
  if (path === "/api/v1/models") return json(200, MODELS);
  if (path === "/api/v1/documents") return json(200, { documents: [] });
  if (path.startsWith("/api/v1/browser/searches/")) {
    stopped.push(path);
    return new Response(null, { status: stopStatus });
  }
  return (await cleaned.handle(url, init)) ?? chats.handle(url, init) ?? json(404, { detail: "not here" });
}

function open(path = `/chat/${CHAT}`) {
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: vi.fn(api) as unknown as typeof fetch });
  renderWithRouter(
    <AuthProvider client={client} tokens={tokens}>
      <SidebarSlotHarness>
        <Routes>
          <Route path="/chat/:conversationId?" element={<ChatPage />} />
        </Routes>
      </SidebarSlotHarness>
    </AuthProvider>,
    { initialEntries: [path] },
  );
}

function asked(search: ActiveSearch | null, content = ASKING): void {
  chats.addChat(CHAT, {
    model: "auto",
    messages: [savedMessage(1, "user", QUESTION), savedMessage(2, "assistant", content, { model: "Lumogis", search })],
  });
}

const running = (over: Partial<ActiveSearch> = {}): ActiveSearch => ({ id: SEARCH, state: "running", site: "facebook", done: 2, total: 12, ...over });
/** How often the open chat was read. */
const reads = (): number => chats.detailGets.length;
const line = () => screen.findByTestId("market-search-line");
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

describe("a marketplace search in a chat", () => {
  it.each([
    ["waiting", running({ state: "waiting", done: 0, total: 0 }), "Waiting for the browser on your computer…"],
    ["starting", running({ done: 0, total: 0 }), "Searching Facebook Marketplace…"],
    ["reading", running(), "Reading offer 3 of 12"],
    ["at the last offer", running({ done: 12 }), "Reading offer 12 of 12"],
  ])("says where it is while %s, with Stop", async (_name, search, text) => {
    asked(search);
    open();
    const shown = await line();
    expect(within(shown).getByRole("status")).toHaveTextContent(text);
    expect(within(shown).getByRole("button", { name: "Stop" })).toBeEnabled();
  });

  it("reads the chat every 5 seconds while a search is there, shows the answer, then stops reading", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    asked(running());
    open();
    await line();
    const first = reads();
    await wait(4000);
    expect(reads()).toBe(first);
    await wait(1500);
    expect(reads()).toBe(first + 1);

    asked(null, "**DJI drone on Facebook Marketplace**\n\n**Usual price:** $310 to $520");
    await wait(5000);
    await screen.findByText("$310 to $520", { exact: false });
    expect(screen.queryByTestId("market-search-line")).toBeNull();
    const done = reads();
    await wait(20_000);
    expect(reads()).toBe(done);
  });

  it("does not read a chat without a search again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    asked(null);
    open();
    await screen.findByText(ASKING);
    const first = reads();
    await wait(20_000);
    expect(reads()).toBe(first);
  });

  it.each([204, 404])("stops the search and reads the chat again (Core answers %i)", async (status) => {
    stopStatus = status;
    asked(running());
    open();
    const user = userEvent.setup();
    const first = await line();
    const before = reads();
    await user.click(within(first).getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
    expect(stopped).toEqual([`/api/v1/browser/searches/${SEARCH}/stop`]);
    expect(within(first).getByRole("button", { name: "Stopping…" })).toBeDisabled();
    expect(within(first).queryByRole("alert")).toBeNull();
  });

  it("says when Stop did not get through, and lets the member press it again", async () => {
    stopStatus = 500;
    asked(running());
    open();
    const shown = await line();
    await userEvent.setup().click(within(shown).getByRole("button", { name: "Stop" }));
    expect(await within(shown).findByRole("alert")).toHaveTextContent("Couldn't stop the search.");
    expect(within(shown).getByRole("button", { name: "Stop" })).toBeEnabled();
  });

  it("in a chat with a cleaned model sends the question the ordinary way and opens no panel", async () => {
    asked(null);
    cleaned.command = true;
    open();
    const user = userEvent.setup();
    const select = await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(within(select).getByRole("option", { name: "Claude", hidden: true })).toBeTruthy());
    await user.selectOptions(select, "claude");
    await user.type(screen.getByLabelText(/^message$/i), "search eBay for a kids bike");
    // Not even for a moment.
    let opened = false;
    const watch = new MutationObserver(() => (opened ||= screen.queryByTestId("online-preview") !== null));
    watch.observe(document.body, { childList: true, subtree: true });
    await user.click(screen.getByRole("button", { name: /^send/i }));
    await waitFor(() => expect(chats.chatBodies).toHaveLength(1));
    expect(chats.chatBodies[0]).toMatchObject({ model: "auto" });
    expect(chats.chatBodies[0]).not.toHaveProperty("web_search");
    // It is Core's to answer: "stay home" would make it an ordinary turn.
    expect(chats.chatBodies[0]).not.toHaveProperty("stay_home");
    expect(cleaned.steps()).toEqual(["prepare"]);
    watch.disconnect();
    expect(opened).toBe(false);
    expect(screen.getByLabelText(/^message$/i)).toHaveValue("");
  });
});
