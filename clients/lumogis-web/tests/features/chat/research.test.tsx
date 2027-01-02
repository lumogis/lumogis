// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-48 — "Deep research" in the chat, through the real ChatPage: the + menu row and the pill,
// which sends carry `research: true`, what takes the mark off, and the line under the answer with
// Stop. Core is played by `FakeChatCore`; what a run does is proven in pytest.

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import type { ActiveResearch, ConversationDetail } from "../../../src/api/conversations";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { help } from "../../../src/copy/help";
import { ChatPage } from "../../../src/features/chat/ChatPage";
import { answerResearched, answerSearchedWeb } from "../../../src/features/chat/chatTurn";
import { setLastOpenConversationId } from "../../../src/features/chat/useConversations";
import { FakeChatCore, json, savedMessage } from "../../helpers/fakeChatCore";
import { FakeCleanedCore } from "../../helpers/fakeCleanedCore";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { SidebarSlotHarness } from "../../helpers/sidebarSlotHarness";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const attachments = vi.hoisted(() => ({ uploadChatAttachment: vi.fn(), getIngestLimits: vi.fn() }));
vi.mock("../../../src/api/chatAttachments", async (orig) => ({
  ...(await orig<typeof import("../../../src/api/chatAttachments")>()),
  ...attachments,
}));

const CHAT = "11111111-1111-4111-8111-111111111111";
const RUN = "0b9f6f0e-0000-4000-8000-000000000048";
const QUESTION = "what heat pump suits an old house?";
const STARTED = "I'm researching this.";
const STEP = { kind: "web" as const, label: "Deep research", count: 0, ran: true };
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
let available: boolean;
/** Answer the next chat request with a 500 before anything is saved. */
let failNext: boolean;

beforeEach(async () => {
  seedSignedInDevice("u1");
  globalThis.sessionStorage.clear();
  setLastOpenConversationId(null);
  await clear();
  chats = new FakeChatCore();
  chats.answer = { chunks: [STARTED], model: "Lumogis", steps: [STEP] };
  cleaned = new FakeCleanedCore(chats);
  stopped = [];
  stopStatus = 204;
  available = true;
  failNext = false;
});

async function api(input: RequestInfo, init?: RequestInit): Promise<Response> {
  const url = new URL(String(input), "http://x");
  const path = url.pathname;
  const user = { id: "u1", email: "a@b.c", role: "user" };
  if (path.includes("/auth/refresh")) return json(200, { access_token: "a", token_type: "bearer", expires_in: 900, user });
  if (path.includes("/auth/me")) return json(200, user);
  if (path === "/api/v1/models") return json(200, MODELS);
  if (path === "/api/v1/documents") return json(200, { documents: [] });
  if (path === "/api/v1/me/shell") {
    return json(200, {
      email_connected: false,
      can_act: false,
      pending_approvals: 0,
      voice_available: false,
      online_ai_allowed: false,
      knowledge_graph_on: false,
      web_search_available: true,
      research_available: available,
      calendar_on: false,
      feeds_on: false,
      paperless_on: false,
      mailbox_count: 0,
      account_label: null,
    });
  }
  if (path.startsWith("/api/v1/research/")) {
    stopped.push(path);
    return new Response(null, { status: stopStatus });
  }
  if (path === "/api/v1/chat/completions" && failNext) {
    failNext = false;
    return json(500, { detail: "boom" });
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
          <Route path="/chat/temporary" element={<ChatPage key="temporary" temporary />} />
          <Route path="/chat/:conversationId?" element={<ChatPage key="saved" />} />
        </Routes>
      </SidebarSlotHarness>
    </AuthProvider>,
    { initialEntries: [path] },
  );
}

function asked(research: ActiveResearch | null = null, content = "An ordinary answer.", steps = [STEP]): void {
  chats.addChat(CHAT, {
    model: "auto",
    messages: [savedMessage(1, "user", QUESTION), savedMessage(2, "assistant", content, { model: "Lumogis", research, steps })],
  });
}

type User = ReturnType<typeof userEvent.setup>;
const PILL = "composer-research-pill";
const pill = () => screen.queryByTestId(PILL);
const openMenu = async (user: User) => user.click(await screen.findByRole("button", { name: "Attach a file or photo" }));
const row = { name: /Deep research/ };

async function turnOn(user: User): Promise<void> {
  await openMenu(user);
  await user.click(await screen.findByRole("menuitemcheckbox", row, { timeout: 4000 }));
  await screen.findByTestId(PILL);
}

async function send(user: User, text = QUESTION): Promise<void> {
  await user.type(screen.getByLabelText(/^message$/i), text);
  await user.click(screen.getByRole("button", { name: "Send" }));
}

const body = (n: number) => chats.chatBodies[n]!;

describe("the Deep research row", () => {
  it("marks the next question, says what leaves the house, and is off again after it", async () => {
    open("/chat");
    const user = userEvent.setup();
    await turnOn(user);
    expect(pill()).toHaveTextContent("Deep research");
    await user.click(within(pill()!).getByRole("button", { name: /about deep research/i }));
    expect(screen.getByText(help.chat.research)).toBeInTheDocument();

    await send(user);
    await waitFor(() => expect(chats.chatBodies).toHaveLength(1));
    expect(body(0)).toMatchObject({ research: true });
    await waitFor(() => expect(pill()).toBeNull());

    await screen.findByText(STARTED);
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument());
    await send(user, "and what does it cost?");
    await waitFor(() => expect(chats.chatBodies).toHaveLength(2));
    expect(body(1)).not.toHaveProperty("research");
  });

  it("is turned off by the pill's X", async () => {
    open("/chat");
    const user = userEvent.setup();
    await turnOn(user);
    await user.click(screen.getByRole("button", { name: "Turn off deep research" }));
    expect(pill()).toBeNull();
    await send(user);
    await waitFor(() => expect(chats.chatBodies).toHaveLength(1));
    expect(body(0)).not.toHaveProperty("research");
  });

  it("is sent instead of web search", async () => {
    open("/chat");
    const user = userEvent.setup();
    await openMenu(user);
    await user.click(await screen.findByRole("menuitemcheckbox", { name: /Search the web/ }, { timeout: 4000 }));
    await turnOn(user);
    expect(screen.queryByTestId("composer-web-search-pill")).toBeNull();
    await send(user);
    await waitFor(() => expect(chats.chatBodies).toHaveLength(1));
    expect(body(0)).toMatchObject({ research: true });
    expect(body(0)).not.toHaveProperty("web_search");
  });

  it("is not offered when the shell says it is not available", async () => {
    available = false;
    open("/chat");
    const user = userEvent.setup();
    await openMenu(user);
    expect(await screen.findByRole("menuitemcheckbox", { name: /Search the web/ }, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.queryByRole("menuitemcheckbox", row)).toBeNull();
  });

  it("is not offered in a temporary chat", async () => {
    open("/chat/temporary");
    await screen.findByLabelText(/^message$/i);
    const add = screen.queryByRole("button", { name: "Attach a file or photo" });
    if (add !== null) await userEvent.setup().click(add);
    expect(screen.queryByRole("menuitemcheckbox", row)).toBeNull();
  });

  it("opens no panel with a cleaned model", async () => {
    asked(null, "An ordinary answer.", []);
    open();
    const user = userEvent.setup();
    const select = await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(within(select).getByRole("option", { name: "Claude", hidden: true })).toBeTruthy());
    await user.selectOptions(select, "claude");
    await turnOn(user);
    await send(user, "compare two phone plans");
    await waitFor(() => expect(chats.chatBodies).toHaveLength(1));
    expect(body(0)).toMatchObject({ research: true });
    expect(screen.queryByTestId("online-preview")).toBeNull();
    expect(cleaned.steps()).toEqual([]);
  });

  it("does not send while a file is attached, and says why", async () => {
    attachments.getIngestLimits.mockResolvedValue({
      max_file_bytes: 1_000_000,
      max_image_bytes: 1_000_000,
      max_image_pixels: 1_000_000,
      document_extensions: [".txt"],
      image_extensions: [],
      image_mime_types: [],
      ocr_enabled: false,
      max_attachments_per_message: 10,
      chat_ocr_max_pages: 20,
    });
    attachments.uploadChatAttachment.mockResolvedValue({
      attachment_id: "a1",
      filename: "letter.txt",
      kind: "document",
      mime_type: "text/plain",
      size_bytes: 10,
      status: "ready",
      error: null,
      has_text: true,
      text_truncated: false,
      ocr_pages_skipped: 0,
      pages_read_limit: null,
    });
    open("/chat");
    const user = userEvent.setup();
    await turnOn(user);
    await user.upload(await screen.findByTestId("chat-attach-input"), new File(["x"], "letter.txt", { type: "text/plain" }));
    expect(await screen.findByText(/Deep research works without files/)).toBeInTheDocument();
    await user.type(screen.getByLabelText(/^message$/i), QUESTION);
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    await user.keyboard("{Enter}");
    expect(chats.chatBodies).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Turn off deep research" }));
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  });

  it("is kept when Core never saved the question, and Retry sends it again", async () => {
    open("/chat");
    const user = userEvent.setup();
    await turnOn(user);
    failNext = true;
    await send(user);
    await user.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(chats.chatBodies).toHaveLength(1));
    expect(body(0)).toMatchObject({ research: true });
    await waitFor(() => expect(pill()).toBeNull());
  });

  it("Regenerate researches a research question again, and nothing else", async () => {
    asked();
    open();
    const user = userEvent.setup();
    await screen.findByText("An ordinary answer.");
    await user.click(screen.getAllByRole("button", { name: "Regenerate" })[0]!);
    await waitFor(() => expect(chats.chatBodies).toHaveLength(1));
    expect(body(0)).toMatchObject({ research: true });
  });
});

describe("the steps of a research answer", () => {
  const detail = (label: string) =>
    ({ messages: [savedMessage(1, "user", QUESTION), savedMessage(2, "assistant", "x", { steps: [{ ...STEP, label }] })] }) as unknown as ConversationDetail;

  it("mark the question as researched, not as searched on the web", () => {
    const d = detail("Deep research");
    expect(answerResearched(d, d.messages[0]!)).toBe(true);
    expect(answerSearchedWeb(d, d.messages[0]!)).toBe(false);
    const web = detail("Searched the web");
    expect(answerResearched(web, web.messages[0]!)).toBe(false);
    expect(answerSearchedWeb(web, web.messages[0]!)).toBe(true);
  });
});

describe("a research run in a chat", () => {
  const running = (over: Partial<ActiveResearch> = {}): ActiveResearch => ({ id: RUN, step: "reading", done: 2, total: 12, ...over });
  const line = () => screen.findByTestId("research-line");

  it.each([
    ["waiting", "Waiting for another research to finish…"],
    ["planning", "Planning the research…"],
    ["searching", "Searching the web…"],
    ["reading", "Reading page 3 of 12"],
    ["writing", "Writing the report…"],
  ] as const)("says where it is while %s, with Stop", async (step, text) => {
    asked(running({ step }), STARTED);
    open();
    const shown = await line();
    expect(within(shown).getByRole("status")).toHaveTextContent(text);
    expect(within(shown).getByRole("button", { name: "Stop" })).toBeEnabled();
  });

  it("stops the run and reads the chat again", async () => {
    asked(running(), STARTED);
    open();
    const user = userEvent.setup();
    const shown = await line();
    const before = chats.detailGets.length;
    await user.click(within(shown).getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(chats.detailGets.length).toBeGreaterThan(before));
    expect(stopped).toEqual([`/api/v1/research/${RUN}/stop`]);
  });

  it("says when Stop did not get through", async () => {
    stopStatus = 500;
    asked(running(), STARTED);
    open();
    const shown = await line();
    await userEvent.setup().click(within(shown).getByRole("button", { name: "Stop" }));
    expect(await within(shown).findByRole("alert")).toHaveTextContent("Couldn't stop the research.");
    expect(within(shown).getByRole("button", { name: "Stop" })).toBeEnabled();
  });

  it("reads the chat again until the report is there", { timeout: 20_000 }, async () => {
    asked(running(), STARTED);
    open();
    await line();
    asked(null, "**Report** about heat pumps.");
    await screen.findByText("about heat pumps.", { exact: false }, { timeout: 9000 });
    expect(screen.queryByTestId("research-line")).toBeNull();
  });

  it.each([
    ["a research run", { research: { id: RUN, step: "reading" as const, done: 2, total: 12 } }, "research-line"],
    ["a price search", { search: { id: RUN, state: "running" as const, site: "ebay" as const, done: 1, total: 3 } }, null],
  ])("offers no Fork on an answer %s is still working on", async (_name, working, testId) => {
    chats.addChat(CHAT, {
      model: "auto",
      messages: [
        savedMessage(1, "user", "hello"),
        savedMessage(2, "assistant", "Hi there.", { model: "Lumogis" }),
        savedMessage(3, "user", QUESTION),
        savedMessage(4, "assistant", STARTED, { model: "Lumogis", ...working }),
      ],
    });
    open();
    const user = userEvent.setup();
    await screen.findByText(STARTED);
    if (testId !== null) await screen.findByTestId(testId);
    const [finished, unfinished] = await screen.findAllByRole("button", { name: "More actions" });
    // Fork on the finished answer above: the page is ready for it.
    await user.click(finished!);
    await screen.findByRole("menuitem", { name: "Fork from here" });
    await user.keyboard("{Escape}");
    await user.click(unfinished!);
    await screen.findByRole("menu");
    expect(screen.queryByRole("menuitem", { name: "Fork from here" })).toBeNull();
  });
});
