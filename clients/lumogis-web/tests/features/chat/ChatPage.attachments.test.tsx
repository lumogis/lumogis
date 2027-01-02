// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1017 W9 — attaching files and photos on the chat page: the send flow around a file
// that is still being read, the refusals, the notes under an answer, and the saved
// message's chips.
//
// Core's side is NOT asserted here (pytest proves it): what a file's text does to the
// answer, the token budget, which model sees a photo, Library filing, and who may open a
// file. This page only decides what to send and what to show. The upload itself is mocked
// at the api module (an XMLHttpRequest upload, covered in clientUploadWithProgress.test.ts).

import { SidebarSlotHarness } from "../../helpers/sidebarSlotHarness";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { StrictMode } from "react";
import { Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatAttachment, IngestLimits } from "../../../src/api/chatAttachments";
import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ChatPage } from "../../../src/features/chat/ChatPage";
import { setLastOpenConversationId } from "../../../src/features/chat/useConversations";
import {
  DRAFT_MAX_CHARS,
  clearAllDrafts,
  getDraft,
  makeChatDraftKey,
  setDraft,
} from "../../../src/pwa/drafts";
import { FakeChatCore, savedMessage } from "../../helpers/fakeChatCore";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const api = vi.hoisted(() => ({
  uploadChatAttachment: vi.fn(),
  getChatAttachment: vi.fn(),
  deleteChatAttachment: vi.fn(),
  retryChatAttachment: vi.fn(),
  getIngestLimits: vi.fn(),
  attachLibraryDocument: vi.fn(),
}));
vi.mock("../../../src/api/chatAttachments", async (orig) => ({
  ...(await orig<typeof import("../../../src/api/chatAttachments")>()),
  ...api,
}));

const LIMITS: IngestLimits = {
  max_file_bytes: 200 * 1024 * 1024,
  max_image_bytes: 20 * 1024 * 1024,
  max_image_pixels: 40_000_000,
  document_extensions: [".pdf", ".txt"],
  image_extensions: [".jpg", ".jpeg", ".png", ".webp"],
  image_mime_types: ["image/jpeg", "image/png", "image/webp"],
  ocr_enabled: true,
  max_attachments_per_message: 10,
  chat_ocr_max_pages: 20,
};

function attachment(over: Partial<ChatAttachment> = {}): ChatAttachment {
  return {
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
    ...over,
  };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function models(acceptsImages: boolean): Response {
  return json(200, {
    models: [{ id: "claude", label: "Claude", is_local: false, enabled: true, provider: "anthropic", accepts_images: acceptsImages }],
    // The household picked the online model; the page itself never does.
    default_model_id: "claude",
  });
}

function okStream(): Response {
  const enc = new TextEncoder();
  const chunk = (delta: object, finish: string | null = null): string =>
    `data: ${JSON.stringify({ id: "x", object: "chat.completion.chunk", created: 1, model: "m", choices: [{ index: 0, delta, finish_reason: finish }] })}\n\n`;
  return new Response(
    new ReadableStream<Uint8Array>({
      start(c) {
        c.enqueue(enc.encode(chunk({ content: "ok" })));
        c.enqueue(enc.encode(chunk({}, "stop")));
        c.enqueue(enc.encode("data: [DONE]\n\n"));
        c.close();
      },
    }),
    { status: 200, headers: { "Content-Type": "text/event-stream" } },
  );
}

interface Cfg {
  core?: FakeChatCore;
  acceptsImages?: boolean;
  /** Replace the chat route (e.g. to refuse once). */
  chat?: (init?: RequestInit) => Response | Promise<Response>;
  /** Make a read of a saved chat wait. */
  holdRead?: (path: string) => Promise<void> | undefined;
}

function buildClient(cfg: Cfg = {}): ApiClient {
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = String(input);
    const path = new URL(url, "http://x").pathname;
    if (url.includes("/auth/refresh"))
      return json(200, { access_token: "ax-1", token_type: "bearer", expires_in: 900, user: { id: "u1", email: "a@home.lan", role: "user" } });
    if (url.includes("/auth/me")) return json(200, { id: "u1", email: "a@home.lan", role: "user" });
    if (path === "/api/v1/documents") return json(200, { documents: [{ document_id: 1, in_flight_job_id: null, display_name: "n.md", file_path: "/n.md", file_type: ".md", chunk_count: 1, entity_count: 0, scope: "personal", status: "indexed", indexed_at: null, error_message: null }] });
    if (path === "/api/v1/models") return models(cfg.acceptsImages ?? true);
    if (url.includes("/api/v1/me/privacy-mode"))
      return json(200, { instance: { privacy_mode: "local_only", privacy_effective: "local_only" }, user_restriction: "inherit", privacy_effective: "local_only", choices: ["local_only"] });
    if (url.includes("/api/v1/me/wow-state"))
      return json(200, { entities_ready: false, top_entities: [], wow_dismissed_at: null, onboarding_completed_at: "2026-01-01T00:00:00Z" });
    if (path === "/api/v1/chat/completions" && cfg.chat) return cfg.chat(init);
    if ((init?.method ?? "GET") === "GET") await cfg.holdRead?.(path);
    const answered = cfg.core?.handle(new URL(url, "http://x"), init);
    if (answered !== undefined) return answered;
    if (path === "/api/v1/conversations") return json(200, { conversations: [] });
    throw new Error(`unexpected fetch: ${url}`);
  });
  return new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
}

function renderChat(client: ApiClient, path = "/chat", inSidebar = true) {
  return renderWithRouter(
    <AuthProvider client={client} tokens={new AccessTokenStore()}>
      <SidebarSlotHarness inSidebar={inSidebar}>
        <Routes>
          <Route path="/chat/:conversationId?" element={<ChatPage />} />
        </Routes>
      </SidebarSlotHarness>
    </AuthProvider>,
    { initialEntries: [path] },
  );
}

const CHAT_ID = "11111111-1111-4111-8111-111111111111";
const txt = (name = "letter.txt"): File => new File(["dear me"], name, { type: "text/plain" });
const png = (name = "photo.png"): File => new File(["png"], name, { type: "image/png" });

async function attach(user: ReturnType<typeof userEvent.setup>, ...files: File[]): Promise<void> {
  const input = await screen.findByTestId("chat-attach-input");
  await user.upload(input, files);
}
const messageBox = (): HTMLElement => screen.getByLabelText(/^message$/i);
const sendButton = (): HTMLElement => screen.getByRole("button", { name: "Send" });

beforeEach(async () => {
  seedSignedInDevice("u1");
  globalThis.sessionStorage.clear();
  setLastOpenConversationId(null);
  await clear();
  Object.values(api).forEach((m) => m.mockReset());
  api.getIngestLimits.mockResolvedValue(LIMITS);
  api.deleteChatAttachment.mockResolvedValue(undefined);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: vi.fn(() => "blob:preview"), revokeObjectURL: vi.fn() }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ChatPage attachments — sending (LUM-1017 W9)", () => {
  it("a ready file is sent by id; the chips leave the composer and show on the question", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.attachmentNames.a1 = "letter.txt";
    api.uploadChatAttachment.mockResolvedValue(attachment());
    renderChat(buildClient({ core }));

    await attach(user, txt());
    await screen.findByText("Ready");
    await user.type(messageBox(), "Summarise this");
    await user.click(sendButton());

    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.attachment_ids).toEqual(["a1"]);
    expect((core.chatBodies[0]!.messages as Array<{ content: string }>).at(-1)!.content).toBe("Summarise this");
    // The chip moved from the composer to the question.
    const question = await screen.findByLabelText("user message");
    expect(within(question).getByText("letter.txt")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Attached files" })).toBeNull();
    // Core files it only on send, so nothing was deleted.
    expect(api.deleteChatAttachment).not.toHaveBeenCalled();
  });

  it("a message with no text is the question 'What is in this file?' (or 'these files')", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    api.uploadChatAttachment
      .mockResolvedValueOnce(attachment({ attachment_id: "a1" }))
      .mockResolvedValueOnce(attachment({ attachment_id: "a2", filename: "a.txt" }))
      .mockResolvedValueOnce(attachment({ attachment_id: "a3", filename: "b.txt" }));
    renderChat(buildClient({ core }));

    await attach(user, txt());
    await screen.findByText("Ready");
    await user.click(sendButton());
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect((core.chatBodies[0]!.messages as Array<{ content: string }>).at(-1)!.content).toBe("What is in this file?");

    await screen.findAllByLabelText("assistant message");
    await attach(user, txt("a.txt"), txt("b.txt"));
    await waitFor(() => expect(screen.getAllByText("Ready")).toHaveLength(2));
    await user.click(sendButton());
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect((core.chatBodies[1]!.messages as Array<{ content: string }>).at(-1)!.content).toBe("What is in these files?");
  });

  it("Send while a file is still being read waits, keeps the text and chip, and sends by itself when ready", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    api.uploadChatAttachment.mockResolvedValue(attachment({ status: "reading" }));
    let polls = 0;
    api.getChatAttachment.mockImplementation(async () => attachment({ status: ++polls < 2 ? "reading" : "ready" }));
    renderChat(buildClient({ core }));

    await attach(user, txt());
    await screen.findByText("Reading…");
    await user.type(messageBox(), "When is it due?");
    await user.click(sendButton());

    expect(await screen.findByText("Waiting for letter.txt to be read…")).toBeInTheDocument();
    expect(core.chatBodies).toHaveLength(0);
    expect(messageBox()).toHaveValue("When is it due?");
    expect(screen.getByRole("list", { name: "Attached files" })).toBeInTheDocument();

    // The poll reports ready, and the message goes without another click.
    await waitFor(() => expect(core.chatBodies).toHaveLength(1), { timeout: 5000 });
    expect(core.chatBodies[0]!.attachment_ids).toEqual(["a1"]);
    expect((core.chatBodies[0]!.messages as Array<{ content: string }>).at(-1)!.content).toBe("When is it due?");
    await waitFor(() => expect(screen.queryByText(/Waiting for/)).toBeNull());
  });

  it("Cancel stops the waiting and keeps everything in the composer", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    api.uploadChatAttachment.mockResolvedValue(attachment({ status: "reading" }));
    api.getChatAttachment.mockResolvedValue(attachment({ status: "reading" }));
    renderChat(buildClient({ core }));

    await attach(user, txt());
    await user.type(messageBox(), "Hi");
    await user.click(sendButton());
    await screen.findByText(/Waiting for letter\.txt/);
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByText(/Waiting for/)).toBeNull();
    expect(messageBox()).toHaveValue("Hi");
    expect(core.chatBodies).toHaveLength(0);
  });

  it("after 60 seconds of waiting it says this is taking longer than usual", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) });
    api.uploadChatAttachment.mockResolvedValue(attachment({ status: "reading" }));
    api.getChatAttachment.mockResolvedValue(attachment({ status: "reading" }));
    renderChat(buildClient({ core: new FakeChatCore() }));

    await attach(user, txt());
    await user.type(messageBox(), "Hi");
    await user.click(sendButton());
    await screen.findByText(/Waiting for letter\.txt/);
    expect(screen.queryByText("This is taking longer than usual.")).toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(61_000);
    });
    expect(screen.getByText("This is taking longer than usual.")).toBeInTheDocument();
  });

  it("a failed chip blocks the send until it is removed or retried", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    api.uploadChatAttachment.mockResolvedValue(attachment({ status: "failed", error: "extract_failed", has_text: false }));
    renderChat(buildClient({ core }));

    await attach(user, txt());
    await screen.findByText("Couldn't read this file");
    await user.type(messageBox(), "Hi");
    await user.click(sendButton());

    expect(await screen.findByText("Remove or retry letter.txt before sending.")).toBeInTheDocument();
    expect(core.chatBodies).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "Remove letter.txt" }));
    expect(screen.queryByText("Remove or retry letter.txt before sending.")).toBeNull();
    await user.click(sendButton());
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]).not.toHaveProperty("attachment_ids");
  });

  it("a 409 attachment_not_ready from Core returns to waiting, then sends when the file is ready", async () => {
    const user = userEvent.setup();
    const bodies: Array<Record<string, unknown>> = [];
    api.uploadChatAttachment.mockResolvedValue(attachment());
    api.getChatAttachment.mockResolvedValue(attachment());
    renderChat(
      buildClient({
        chat: (init) => {
          bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
          return bodies.length === 1
            ? json(409, { detail: { error: "attachment_not_ready", attachment_ids: ["a1"] } })
            : okStream();
        },
      }),
    );

    await attach(user, txt());
    await screen.findByText("Ready");
    await user.type(messageBox(), "Hi");
    await user.click(sendButton());

    await waitFor(() => expect(bodies).toHaveLength(2), { timeout: 5000 });
    expect(bodies[1]!.attachment_ids).toEqual(["a1"]);
    expect(bodies[1]!.user_message_id).not.toBe(bodies[0]!.user_message_id); // the first was never saved
  });

  it("a 503 attachment_context_failed keeps the text and the ready chips; a resend sends the same ids", async () => {
    const user = userEvent.setup();
    const bodies: Array<Record<string, unknown>> = [];
    api.uploadChatAttachment.mockResolvedValue(attachment());
    renderChat(
      buildClient({
        chat: (init) => {
          bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
          return bodies.length === 1 ? json(503, { detail: { error: "attachment_context_failed" } }) : okStream();
        },
      }),
    );

    await attach(user, txt());
    await screen.findByText("Ready");
    await user.type(messageBox(), "Summarise");
    await user.click(sendButton());

    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(messageBox()).toHaveValue("Summarise");
    expect(screen.getByRole("button", { name: "Remove letter.txt" })).toBeInTheDocument();
    expect(screen.queryByLabelText("user message")).toBeNull(); // no "not sent" copy of it in the transcript

    await user.click(sendButton());
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1]!.attachment_ids).toEqual(bodies[0]!.attachment_ids);
    expect(bodies[1]!.attachment_ids).toEqual(["a1"]);
  });
});

describe("ChatPage attachments — the wait belongs to its chat (LUM-1017)", () => {
  const OTHER_ID = "22222222-2222-4222-8222-222222222222";

  /** The browser's Back and Forward: router history, not the page's own buttons. */
  function History(): JSX.Element {
    const navigate = useNavigate();
    return (
      <>
        <button type="button" onClick={() => void navigate(-1)}>history back</button>
        <button type="button" onClick={() => void navigate(1)}>history forward</button>
        <button type="button" onClick={() => void navigate("/elsewhere")}>leave the chat page</button>
        <button type="button" onClick={() => void navigate("/chat", { state: { newChat: true } })}>open the chat page</button>
      </>
    );
  }

  function renderTwoChats(cfg: Cfg): void {
    const core = cfg.core!;
    core.addChat(OTHER_ID, { model: "claude", messages: [savedMessage(1, "user", "Other question"), savedMessage(2, "assistant", "Other answer")] });
    core.addChat(CHAT_ID, { model: "claude", messages: [savedMessage(3, "user", "First question"), savedMessage(4, "assistant", "First answer")] });
    renderWithRouter(
      <AuthProvider client={buildClient(cfg)} tokens={new AccessTokenStore()}>
        <SidebarSlotHarness inSidebar>
          <Routes>
            <Route path="/chat/:conversationId?" element={<ChatPage />} />
          </Routes>
        </SidebarSlotHarness>
        <History />
      </AuthProvider>,
      { initialEntries: [`/chat/${OTHER_ID}`, `/chat/${CHAT_ID}`] },
    );
  }

  it("history back while waiting sends nothing when the file is ready, there or on return", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    let status: ChatAttachment["status"] = "reading";
    api.uploadChatAttachment.mockResolvedValue(attachment({ status: "reading" }));
    api.getChatAttachment.mockImplementation(async () => attachment({ status }));
    renderTwoChats({ core });

    await screen.findByText("First answer");
    await attach(user, txt());
    await user.type(messageBox(), "Private question");
    await user.click(sendButton());
    await screen.findByText(/Waiting for letter\.txt/);

    await user.click(screen.getByRole("button", { name: "history back" }));
    await screen.findByText("Other answer");
    expect(screen.queryByText(/Waiting for/)).toBeNull();
    status = "ready";
    // The file waits in its own chat (LUM-1191): it is not here, and nothing is sent.
    expect(screen.queryByRole("list", { name: "Attached files" })).toBeNull();
    expect(core.chatBodies).toHaveLength(0);
    expect(screen.queryByText(/Waiting for/)).toBeNull();

    await user.click(screen.getByRole("button", { name: "history forward" }));
    await screen.findByText("First answer");
    await screen.findByText("Ready", undefined, { timeout: 5000 });
    expect(screen.queryByText(/Waiting for/)).toBeNull();
    expect(core.chatBodies).toHaveLength(0);
  });

  it("a 409 attachment_not_ready read after leaving the chat starts no wait, even after returning", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    let sends = 0;
    let finishBody: () => void = () => undefined;
    api.uploadChatAttachment.mockResolvedValue(attachment());
    api.getChatAttachment.mockResolvedValue(attachment());
    renderTwoChats({
      core,
      chat: () => {
        sends += 1;
        const body = new ReadableStream<Uint8Array>({
          start(c) {
            finishBody = () => {
              c.enqueue(new TextEncoder().encode(JSON.stringify({ detail: { error: "attachment_not_ready", attachment_ids: ["a1"] } })));
              c.close();
            };
          },
        });
        return new Response(body, { status: 409, headers: { "Content-Type": "application/json" } });
      },
    });

    await screen.findByText("First answer");
    await attach(user, txt());
    await screen.findByText("Ready");
    await user.type(messageBox(), "Private question");
    await user.click(sendButton());
    await waitFor(() => expect(sends).toBe(1));

    await user.click(screen.getByRole("button", { name: "history back" }));
    await screen.findByText("Other answer");
    await user.click(screen.getByRole("button", { name: "history forward" }));
    await screen.findByText("First answer");
    await act(async () => {
      finishBody();
      await new Promise((r) => setTimeout(r, 50));
    });
    await screen.findByText("Ready", undefined, { timeout: 5000 });
    expect(screen.queryByText(/Waiting for/)).toBeNull();
    expect(sends).toBe(1);
  });
});

describe("ChatPage attachments — drop, paste, hint and notes (LUM-1017 W9)", () => {
  it("dropping files on the page attaches them, with a 'Drop to attach' overlay while dragging", async () => {
    api.uploadChatAttachment.mockResolvedValue(attachment());
    renderChat(buildClient({ core: new FakeChatCore() }));
    const page = await screen.findByTestId("chat-page");
    await screen.findByTestId("chat-attach-input");

    const dataTransfer = { types: ["Files"], files: [txt()], dropEffect: "none" };
    fireEvent.dragEnter(page, { dataTransfer });
    expect(await screen.findByText("Drop to attach")).toBeInTheDocument();
    fireEvent.drop(page, { dataTransfer });

    expect(await screen.findByText("letter.txt")).toBeInTheDocument();
    expect(screen.queryByText("Drop to attach")).toBeNull();
    expect(api.uploadChatAttachment).toHaveBeenCalledTimes(1);
  });

  it("a drag that carries no files is left alone", async () => {
    renderChat(buildClient({ core: new FakeChatCore() }));
    const page = await screen.findByTestId("chat-page");
    const notCancelled = fireEvent.dragEnter(page, { dataTransfer: { types: ["text/plain"], files: [] } });
    expect(notCancelled).toBe(true);
    expect(screen.queryByText("Drop to attach")).toBeNull();
  });

  it("pasting a picture with no text attaches it", async () => {
    api.uploadChatAttachment.mockResolvedValue(attachment({ kind: "image", filename: "photo.png" }));
    renderChat(buildClient({ core: new FakeChatCore() }));
    await screen.findByTestId("chat-attach-input");
    fireEvent.paste(messageBox(), { clipboardData: { getData: () => "", files: [png()], types: ["Files"] } });
    expect(await screen.findByText("photo.png")).toBeInTheDocument();
  });

  it("LUM-1048: on a touch screen + opens the Add sheet; choosing Files adds a chip", async () => {
    vi.stubGlobal(
      "matchMedia",
      vi.fn((q: string) => ({ matches: q.includes("coarse"), media: q, addEventListener() {}, removeEventListener() {} })),
    );
    try {
      const user = userEvent.setup();
      api.uploadChatAttachment.mockResolvedValue(attachment({ filename: "quote.pdf" }));
      renderChat(buildClient({ core: new FakeChatCore() }));
      await user.click(await screen.findByRole("button", { name: "Attach a file or photo" }));
      const sheet = await screen.findByRole("dialog", { name: "Add" });
      for (const name of ["Camera", "Photos", "Files"]) {
        expect(within(sheet).getByRole("button", { name })).toBeInTheDocument();
      }
      const input = screen.getByTestId("chat-attach-input") as HTMLInputElement;
      const clicked = vi.spyOn(input, "click").mockImplementation(() => {});
      await user.click(within(sheet).getByRole("button", { name: "Files" }));
      expect(clicked).toHaveBeenCalled();
      await user.upload(input, new File(["%PDF"], "quote.pdf", { type: "application/pdf" }));
      expect(await screen.findByText("quote.pdf")).toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("LUM-1048: with the sidebar laid out the list is in its slot, one sidebar, and no Chats button", async () => {
    renderChat(buildClient({ core: new FakeChatCore() }));
    const slot = await screen.findByTestId("sidebar-chats");
    await waitFor(() => expect(within(slot).getByTestId("conversation-sidebar")).toBeInTheDocument());
    expect(within(slot).getByRole("button", { name: "New chat" })).toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Conversations" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Chats" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Start a new chat" })).toBeNull();
  });

  it("LUM-1048: with the sidebar collapsed or hidden the Chats button opens the drawer", async () => {
    const user = userEvent.setup();
    renderChat(buildClient({ core: new FakeChatCore() }), "/chat", false);
    await user.click(await screen.findByRole("button", { name: "Chats" }));
    const drawer = await screen.findByRole("dialog", { name: "Chats" });
    expect(within(drawer).getByRole("button", { name: "Close" })).toBeInTheDocument();
    expect(within(drawer).getByRole("button", { name: "Search chats" })).toBeInTheDocument();
    expect(within(drawer).getByRole("link", { name: "Your account" })).toBeInTheDocument();
    expect(within(drawer).getByRole("button", { name: "New chat" })).toBeInTheDocument();
    expect(within(screen.getByTestId("sidebar-chats")).queryByTestId("conversation-sidebar")).toBeNull();
  });

  it("the picker takes what Core reads, and no capture attribute", async () => {
    renderChat(buildClient({ core: new FakeChatCore() }));
    const input = await screen.findByTestId("chat-attach-input");
    await waitFor(() => expect(input.getAttribute("accept")).toContain(".pdf"));
    expect(input.getAttribute("accept")).toContain("image/webp");
    expect(input).not.toHaveAttribute("capture");
    expect(input).toHaveAttribute("multiple");
  });

  it("with a model that cannot see photos, a photo chip shows the hint; a model that can shows none", async () => {
    const user = userEvent.setup();
    api.uploadChatAttachment.mockResolvedValue(attachment({ kind: "image", filename: "photo.png" }));
    const blind = renderChat(buildClient({ core: new FakeChatCore(), acceptsImages: false }));
    await screen.findByRole("combobox", { name: "Model" });
    await attach(user, png());
    expect(await screen.findByText("This model reads the text in photos.")).toBeInTheDocument();
    blind.unmount();

    renderChat(buildClient({ core: new FakeChatCore(), acceptsImages: true }));
    await screen.findByRole("combobox", { name: "Model" });
    await attach(user, png());
    await screen.findByText("photo.png");
    expect(screen.queryByText("This model reads the text in photos.")).toBeNull();
  });

  it("a note under the answer says when the model could not see the photo, and keeps it after the chat reloads", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["It says hello."], attachments: [{ attachment_id: "a1", image_sent: false, text: "none" }] };
    api.uploadChatAttachment.mockResolvedValue(attachment({ kind: "image", filename: "photo.png", has_text: false }));
    renderChat(buildClient({ core, acceptsImages: false }));

    await attach(user, png());
    await screen.findByText("Ready — no text found");
    await user.type(messageBox(), "What is it?");
    await user.click(sendButton());

    const note = await screen.findByText(/This model can't see images, and Lumogis found no text in the photo/);
    expect(note).toBeInTheDocument();
    await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(0));
    await screen.findByText("It says hello.");
    // The turn has been replaced by the saved copy by now, and the note is still there.
    await waitFor(() => expect(screen.getAllByLabelText("user message")).toHaveLength(1));
    expect(screen.getByText(/found no text in the photo/)).toBeInTheDocument();
  });

  it("a long file's answer says Lumogis used the parts that fit", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["Part one."], attachments: [{ attachment_id: "a1", image_sent: false, text: "partial" }] };
    api.uploadChatAttachment.mockResolvedValue(attachment());
    renderChat(buildClient({ core }));
    await attach(user, txt());
    await screen.findByText("Ready");
    await user.click(sendButton());
    expect(await screen.findByText("letter.txt is long, so Lumogis used the parts that fit.")).toBeInTheDocument();
  });
});

describe("ChatPage attachments — saved messages and resends (LUM-1017 W9)", () => {
  function chatWithAttachment(core: FakeChatCore): void {
    core.addChat(CHAT_ID, {
      model: "claude",
      messages: [
        savedMessage(1, "user", "What does it say?", {
          attachments: [{ attachment_id: "a1", filename: "letter.pdf", kind: "document", document_id: 7, library: "kept" }],
        }),
        savedMessage(2, "assistant", "It says hello."),
      ],
    });
  }

  it("a saved question shows its file, linked to the Library document", async () => {
    const core = new FakeChatCore();
    chatWithAttachment(core);
    renderChat(buildClient({ core }), `/chat/${CHAT_ID}`);
    const link = await screen.findByRole("link", { name: /letter\.pdf/ });
    expect(link).toHaveAttribute("href", "/documents/7");
  });

  it("Regenerate resends the original question's attachment ids", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    chatWithAttachment(core);
    core.answer = { chunks: ["Again."] };
    renderChat(buildClient({ core }), `/chat/${CHAT_ID}`);
    await screen.findByText("It says hello.");

    await user.click(screen.getAllByRole("button", { name: "Regenerate" })[0]!);

    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.replaces_message_id).toBe(savedMessage(1, "user", "").message_id);
    expect(core.chatBodies[0]!.attachment_ids).toEqual(["a1"]);
    // The question being sent shows its file at once.
    expect(await screen.findByText("letter.pdf")).toBeInTheDocument();
  });

  it("Edit resends the attachment ids of the edited question", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    chatWithAttachment(core);
    renderChat(buildClient({ core }), `/chat/${CHAT_ID}`);
    await screen.findByText("It says hello.");

    await user.click(screen.getAllByRole("button", { name: "Edit" })[0]!);
    const box = await screen.findByDisplayValue("What does it say?");
    await user.clear(box);
    await user.type(box, "Who is it from?");
    await user.click(within(box.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));

    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.attachment_ids).toEqual(["a1"]);
    expect((core.chatBodies[0]!.messages as Array<{ content: string }>).at(-1)!.content).toBe("Who is it from?");
  });
});

describe("ChatPage, ask about a document (LUM-1030 W6)", () => {
  function StateProbe(): JSX.Element {
    const loc = useLocation();
    return <p data-testid="state" data-state={JSON.stringify(loc.state)} />;
  }

  it("attaches the document once, shows its chip, sends nothing, and stays a new chat", async () => {
    const core = new FakeChatCore();
    api.attachLibraryDocument.mockResolvedValue(
      attachment({ attachment_id: "lib1", filename: "Lease.pdf", size_bytes: 0, source: "library" }),
    );
    const client = buildClient({ core });
    renderWithRouter(
      <StrictMode>
        <AuthProvider client={client} tokens={new AccessTokenStore()}>
          <SidebarSlotHarness inSidebar>
            <Routes>
              <Route path="/chat/:conversationId?" element={<ChatPage />} />
            </Routes>
          </SidebarSlotHarness>
          <StateProbe />
        </AuthProvider>
      </StrictMode>,
      { initialEntries: [{ pathname: "/chat", state: { newChat: true, attachDocumentId: 5 } }] },
    );

    const chip = await screen.findByTestId("attachment-chip");
    expect(chip).toHaveTextContent("Lease.pdf");
    await waitFor(() => expect(chip).toHaveAttribute("data-phase", "ready"));
    // StrictMode runs effects twice; the key ref keeps it to one post.
    expect(api.attachLibraryDocument).toHaveBeenCalledTimes(1);
    expect(api.attachLibraryDocument.mock.calls[0]![1]).toBe(5);
    expect(core.chatBodies).toHaveLength(0);
    await waitFor(() =>
      expect(JSON.parse(screen.getByTestId("state").getAttribute("data-state") ?? "null")).toEqual({ newChat: true }),
    );
  });

  it("the Library chip is sent by id, like an uploaded one", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    api.attachLibraryDocument.mockResolvedValue(
      attachment({ attachment_id: "lib1", filename: "Lease.pdf", size_bytes: 0, source: "library" }),
    );
    const client = buildClient({ core });
    renderWithRouter(
      <AuthProvider client={client} tokens={new AccessTokenStore()}>
        <SidebarSlotHarness inSidebar>
          <Routes>
            <Route path="/chat/:conversationId?" element={<ChatPage />} />
          </Routes>
        </SidebarSlotHarness>
      </AuthProvider>,
      { initialEntries: [{ pathname: "/chat", state: { newChat: true, attachDocumentId: 5 } }] },
    );
    await waitFor(() => expect(screen.getByTestId("attachment-chip")).toHaveAttribute("data-phase", "ready"));
    await user.type(messageBox(), "What is the deposit?");
    await user.click(sendButton());
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.attachment_ids).toEqual(["lib1"]);
    expect(core.chatBodies[0]).not.toHaveProperty("document_id");
  });
});

describe("ChatPage attachments — text and files stay with their chat (LUM-1191)", () => {
  const ROOF = CHAT_ID;
  const GARDEN = "22222222-2222-4222-8222-222222222222";

  function History(): JSX.Element {
    const navigate = useNavigate();
    return (
      <>
        <button type="button" onClick={() => void navigate(-1)}>history back</button>
        <button type="button" onClick={() => void navigate(1)}>history forward</button>
        <button type="button" onClick={() => void navigate("/elsewhere")}>leave the chat page</button>
        <button type="button" onClick={() => void navigate("/chat", { state: { newChat: true } })}>open the chat page</button>
      </>
    );
  }

  function chats(): FakeChatCore {
    const core = new FakeChatCore();
    core.attachmentNames.a1 = "letter.txt";
    core.addChat(GARDEN, { title: "Garden", model: "claude", messages: [savedMessage(1, "user", "Garden Q"), savedMessage(2, "assistant", "Garden A")] });
    core.addChat(ROOF, { title: "Roof", model: "claude", messages: [savedMessage(3, "user", "Roof Q"), savedMessage(4, "assistant", "Roof A")] });
    return core;
  }

  /** `from: "new"` starts on `/chat`; otherwise on Roof, with Garden one step back. */
  function renderPages(cfg: Cfg, from: "roof" | "new" = "roof", strict = false): void {
    const page = (
      <AuthProvider client={buildClient(cfg)} tokens={new AccessTokenStore()}>
        <SidebarSlotHarness inSidebar>
          <Routes>
            <Route path="/chat/:conversationId?" element={<ChatPage />} />
            <Route path="/elsewhere" element={<p>elsewhere</p>} />
          </Routes>
        </SidebarSlotHarness>
        <History />
      </AuthProvider>
    );
    renderWithRouter(strict ? <StrictMode>{page}</StrictMode> : page, {
      initialEntries: from === "roof" ? [`/chat/${GARDEN}`, `/chat/${ROOF}`] : ["/chat"],
    });
  }
  const press = (user: ReturnType<typeof userEvent.setup>, name: string): Promise<void> =>
    user.click(screen.getByRole("button", { name }));
  /** The draft debounce is 400 ms. */
  const persisted = (): Promise<void> => act(() => new Promise<void>((r) => setTimeout(r, 500)));

  const openChat = async (user: ReturnType<typeof userEvent.setup>, title: string): Promise<void> => {
    await user.click(await screen.findByTitle(title));
    await screen.findByText(`${title} A`);
  };
  const newChat = async (user: ReturnType<typeof userEvent.setup>): Promise<void> => {
    await user.click(screen.getAllByRole("button", { name: "New chat" })[0]!);
    await screen.findByTestId("chat-home");
  };
  const back = async (user: ReturnType<typeof userEvent.setup>): Promise<void> => {
    await user.click(screen.getByRole("button", { name: "history back" }));
    await screen.findByText("Garden A");
  };
  const forward = async (user: ReturnType<typeof userEvent.setup>): Promise<void> => {
    await user.click(screen.getByRole("button", { name: "history forward" }));
    await screen.findByText("Roof A");
  };
  const chip = (): HTMLElement | null => screen.queryByRole("button", { name: "Remove letter.txt" });
  const settle = (): Promise<void> => act(() => new Promise<void>((r) => setTimeout(r, 60)));

  /** A chat route whose first answer the test gives when it likes; later ones go to Core. */
  function heldRefusal(core: FakeChatCore) {
    const sent: Array<Record<string, unknown>> = [];
    let answer: (res: Response) => void = () => undefined;
    const chat = (init?: RequestInit): Response | Promise<Response> => {
      sent.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      if (sent.length === 1) return new Promise<Response>((resolve) => (answer = resolve));
      return core.handle(new URL("/api/v1/chat/completions", "http://x"), init) as Response;
    };
    const refuse = async (status: number, error: string): Promise<void> => {
      answer(json(status, { detail: { error } }));
      await settle();
    };
    return { chat, sent, refuse };
  }

  /** On Roof: a file, a question, Send. */
  async function sendPrivate(user: ReturnType<typeof userEvent.setup>, sent: unknown[], withFile = true): Promise<void> {
    if (withFile) {
      await attach(user, txt());
      await screen.findByText("Ready");
    }
    await user.type(messageBox(), "Private question");
    await user.click(sendButton());
    await waitFor(() => expect(sent).toHaveLength(1));
  }

  function expectNothingHere(): void {
    expect(messageBox()).toHaveValue("");
    expect(chip()).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("Private question")).toBeNull();
  }

  /** Nothing reaches the page; leaving aborts the request, as a browser's fetch does. */
  function silent(core: FakeChatCore, saves = false) {
    const sent: Array<Record<string, unknown>> = [];
    const chat = (init?: RequestInit): Response | Promise<Response> => {
      sent.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      if (saves) void core.handle(new URL("/api/v1/chat/completions", "http://x"), init);
      return new Promise<Response>((_, reject) =>
        init!.signal!.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))),
      );
    };
    return { chat, sent };
  }
  const slow = { timeout: 4000 };
  /** Longer than the second look for a saved turn. */
  const looked = (): Promise<void> => act(() => new Promise<void>((r) => setTimeout(r, 1800)));
  const draftOf = (chatId: string): Promise<string | undefined> => getDraft(makeChatDraftKey(chatId));

  it("another chat opened before Core named the turn: question and file wait in their own chat", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = silent(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);

    await openChat(user, "Garden");
    await looked();

    expectNothingHere();
    await openChat(user, "Roof");
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
  });

  it("the same when the request fails before React has shown the other chat, as in a browser", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = silent(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);

    // A bare click: the testing library's `act` would show Garden before the abort is heard.
    const garden = await screen.findByTitle("Garden");
    const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
    const before = env.IS_REACT_ACT_ENVIRONMENT;
    env.IS_REACT_ACT_ENVIRONMENT = false;
    garden.click();
    await new Promise((r) => setTimeout(r, 0));
    env.IS_REACT_ACT_ENVIRONMENT = before;
    await screen.findByText("Garden A");
    await looked();

    expectNothingHere();
    await openChat(user, "Roof");
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
  });

  it("the same when the stream ends quietly on leaving", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const sent: unknown[] = [];
    renderPages({
      core,
      chat: (init) => {
        sent.push(init);
        const body = new ReadableStream<Uint8Array>({
          start(c) {
            init!.signal!.addEventListener("abort", () => c.close());
          },
        });
        return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
      },
    });
    await screen.findByText("Roof A");
    await sendPrivate(user, sent);

    await back(user);
    await looked();

    expectNothingHere();
    await forward(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
  });

  it("back in the chat while it still looks: question and file go into the box", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = silent(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);

    await back(user);
    await forward(user);

    await waitFor(() => expect(messageBox()).toHaveValue("Private question"), slow);
    expect(chip()).not.toBeNull();
  });

  it("a turn Core saved is not put back after leaving", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = silent(core, true);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);

    await openChat(user, "Garden");
    await looked();
    await openChat(user, "Roof");

    expect(messageBox()).toHaveValue("");
    expect(chip()).toBeNull();
    expect(await draftOf(ROOF)).toBeUndefined();
  });

  it("when Core can't be asked, question and file are kept", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = silent(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);

    core.detailMode = { status: 500 };
    await openChat(user, "Garden").catch(() => undefined);

    await waitFor(async () => expect(await draftOf(ROOF)).toBe("Private question"), slow);
  });

  it("a new chat left before Core named the turn: question and file are in the next new chat", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = silent(core);
    renderPages({ core, chat: held.chat }, "new");
    await screen.findByTestId("chat-home");
    await sendPrivate(user, held.sent);

    await openChat(user, "Garden");
    await looked();

    expectNothingHere();
    await newChat(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
  });

  it.each([
    ["kept", false],
    ["taken out again", true],
  ])("the chat page closed before Core named the turn: the words are %s", async (_, saves) => {
    const user = userEvent.setup();
    const core = chats();
    const held = silent(core, saves);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, false);

    await press(user, "leave the chat page");
    await looked();

    expect(await draftOf(ROOF)).toBe(saves ? undefined : "Private question");
  });

  it("Send right after typing leaves no older draft behind", async () => {
    const user = userEvent.setup();
    const core = chats();
    renderPages({ core });
    await screen.findByText("Roof A");
    await user.type(messageBox(), "Half");
    await persisted();
    expect(await draftOf(ROOF)).toBe("Half");

    await user.type(messageBox(), " a question{Enter}");

    await screen.findByText("ok");
    await persisted();
    expect(await draftOf(ROOF)).toBeUndefined();
  });

  /** Core saves the first turn, then the connection breaks. */
  function lost(core: FakeChatCore, onLoss: () => void = () => undefined) {
    const sent: Array<Record<string, unknown>> = [];
    const chat = (init?: RequestInit): Response => {
      sent.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      const answered = core.handle(new URL("/api/v1/chat/completions", "http://x"), init) as Response;
      if (sent.length > 1) return answered;
      onLoss();
      throw new TypeError("Failed to fetch");
    };
    return { chat, sent };
  }

  it("connection lost after Core saved a question with a file: it shows and is not put back", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const conn = lost(core);
    renderPages({ core, chat: conn.chat });
    await screen.findByText("Roof A");

    await sendPrivate(user, conn.sent);

    await screen.findByText("ok");
    expect(screen.getAllByText("Private question")).toHaveLength(1);
    expect(messageBox()).toHaveValue("");
    expect(chip()).toBeNull();
    await persisted();
    expect(await draftOf(ROOF)).toBeUndefined();
  });

  it("the same in a new chat, which gets its address", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const conn = lost(core);
    renderPages({ core, chat: conn.chat }, "new");
    await screen.findByTestId("chat-home");

    await sendPrivate(user, conn.sent);

    await screen.findByText("ok");
    expect(screen.queryByTestId("chat-home")).toBeNull();
    expect(messageBox()).toHaveValue("");
    expect(chip()).toBeNull();
  });

  /** The connection and the look both fail: text and file are back in the box. */
  async function lostAndUnknown(user: ReturnType<typeof userEvent.setup>) {
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const conn = lost(core, () => (core.detailMode = { status: 500 }));
    renderPages({ core, chat: conn.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, conn.sent);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
    core.detailMode = "ok";
    return { core, conn };
  }

  it("unknown whether it was saved: the same words and file are sent with the same id", async () => {
    const user = userEvent.setup();
    const { conn } = await lostAndUnknown(user);

    await user.click(sendButton());

    await screen.findByText("ok");
    expect(conn.sent).toHaveLength(2);
    expect(conn.sent[1]!.user_message_id).toBe(conn.sent[0]!.user_message_id);
    expect(screen.getAllByText("Private question")).toHaveLength(1);
    expect(messageBox()).toHaveValue("");
    expect(chip()).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("changed words are a new question; a file already sent leaves the box and the words stay", async () => {
    const user = userEvent.setup();
    const { conn } = await lostAndUnknown(user);
    await user.type(messageBox(), " again");

    // The page has not read the saved turn yet, which Core says first.
    await user.click(sendButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("This chat changed on another device.");
    await screen.findByText("ok");
    expect(chip()).not.toBeNull();
    await user.click(sendButton());

    expect(
      await screen.findByText("The file was already sent with an earlier message, so it was removed here."),
    ).toBeInTheDocument();
    expect(conn.sent[1]!.user_message_id).not.toBe(conn.sent[0]!.user_message_id);
    expect(messageBox()).toHaveValue("Private question again");
    expect(chip()).toBeNull();
  });

  it("a file sent earlier leaves the box without another read of the chat", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    let sends = 0;
    const chat = (): Response => {
      if (++sends > 1) return json(409, { detail: { error: "attachment_already_sent", attachment_ids: ["a1"] } });
      core.detailMode = { status: 500 };
      throw new TypeError("Failed to fetch");
    };
    renderPages({ core, chat });
    await screen.findByText("Roof A");
    await attach(user, txt());
    await screen.findByText("Ready");
    await user.type(messageBox(), "Private question");
    await user.click(sendButton());
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"), slow);

    await user.click(sendButton());

    expect(
      await screen.findByText("The file was already sent with an earlier message, so it was removed here."),
    ).toBeInTheDocument();
    expect(messageBox()).toHaveValue("Private question");
    expect(chip()).toBeNull();
  });

  it.each([
    ["a question", false],
    ["a question with a file", true],
  ])("%s sent again after Core saved it late shows once", async (_, withFile) => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const sent: Array<Record<string, unknown>> = [];
    let late: RequestInit | undefined;
    renderPages({
      core,
      chat: (init) => {
        sent.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
        if (sent.length > 1) return core.handle(new URL("/api/v1/chat/completions", "http://x"), init) as Response;
        late = init;
        throw new TypeError("Failed to fetch");
      },
    });
    await screen.findByText("Roof A");
    await sendPrivate(user, sent, withFile);
    if (withFile) await waitFor(() => expect(messageBox()).toHaveValue("Private question"), slow);
    else await screen.findByText("Not sent");
    void core.handle(new URL("/api/v1/chat/completions", "http://x"), late);
    // Without a file the words are not in the box: they are typed again.
    if (!withFile) await user.type(messageBox(), "Private question");

    await user.click(sendButton());

    await screen.findByText("ok");
    expect(screen.getAllByText("Private question")).toHaveLength(1);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("Not sent")).toBeNull();
    expect(messageBox()).toHaveValue("");
    expect(chip()).toBeNull();
    // The id is forgotten: the same words now are a new question.
    await user.type(messageBox(), "Private question");
    await user.click(sendButton());
    await waitFor(() => expect(sent).toHaveLength(3));
    expect(sent[2]!.user_message_id).not.toBe(sent[0]!.user_message_id);
  });

  /** A second file that is still being read until `ready()`. */
  function secondFile(): { ready(): void } {
    let status: ChatAttachment["status"] = "reading";
    const second = (): ChatAttachment => attachment({ attachment_id: "a2", filename: "second.txt", status });
    api.uploadChatAttachment.mockResolvedValueOnce(attachment()).mockImplementation(async () => second());
    api.getChatAttachment.mockImplementation(async () => second());
    return { ready: () => (status = "ready") };
  }
  /** Send waits for the second file. */
  async function sendWaiting(user: ReturnType<typeof userEvent.setup>, words: string): Promise<void> {
    await attach(user, txt("second.txt"));
    await screen.findByRole("button", { name: "Remove second.txt" });
    if (words !== "") await user.type(messageBox(), words);
    await user.click(sendButton());
    await screen.findByText(/Waiting for second\.txt/);
  }
  /** Longer than the next poll of a file and the send after it. */
  const polled = (): Promise<void> => act(() => new Promise<void>((r) => setTimeout(r, 1300)));

  it.each([
    ["with words", "Newer words", "Private question\n\nNewer words"],
    ["files only", "", "Private question"],
  ])("words and file put back late end the wait of a newer message (%s)", async (_, words, box) => {
    const user = userEvent.setup();
    const core = chats();
    const file = secondFile();
    let sends = 0;
    renderPages({
      core,
      chat: () => {
        sends += 1;
        throw new TypeError("Failed to fetch");
      },
    });
    await screen.findByText("Roof A");
    await attach(user, txt());
    await screen.findByText("Ready");
    await user.type(messageBox(), "Private question");
    await user.click(sendButton());
    await waitFor(() => expect(sends).toBe(1));
    // Core is still asked whether it saved the first one.
    await sendWaiting(user, words);

    await waitFor(() => expect(messageBox()).toHaveValue(box), slow);
    expect(screen.queryByText(/Waiting for/)).toBeNull();
    file.ready();
    await polled();

    expect(sends).toBe(1);
    expect(chip()).not.toBeNull();
  });

  it.each([
    ["files", true],
    ["words", false],
  ])("%s put back into the open new chat end its wait", async (_, withFile) => {
    const user = userEvent.setup();
    const core = chats();
    const file = secondFile();
    const held = silent(core);
    renderPages({ core, chat: held.chat }, "new");
    await screen.findByTestId("chat-home");
    // Only a file, or only words: one kind comes back.
    if (withFile) {
      await attach(user, txt());
      await screen.findByText("Ready");
    } else {
      api.uploadChatAttachment.mockReset();
      api.uploadChatAttachment.mockImplementation(async () => attachment({ attachment_id: "a2", filename: "second.txt", status: "reading" }));
      await user.type(messageBox(), "Private question");
    }
    await user.click(sendButton());
    await waitFor(() => expect(held.sent).toHaveLength(1));
    await openChat(user, "Garden");
    await newChat(user);
    await sendWaiting(user, "");

    if (withFile) await waitFor(() => expect(chip()).not.toBeNull(), slow);
    else await waitFor(() => expect(messageBox()).toHaveValue("Private question"), slow);
    expect(screen.queryByText(/Waiting for/)).toBeNull();
    file.ready();
    await polled();

    expect(held.sent).toHaveLength(1);
  });

  it("a refusal read after the chat was left shows nothing in the other chat; text and file wait in their own", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);

    await back(user);
    await held.refuse(503, "attachment_context_failed");

    expectNothingHere();
    await forward(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
  });

  it("the same when leaving breaks the refusal's body, as in a browser", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    let sends = 0;
    renderPages({
      core,
      chat: (init) => {
        sends += 1;
        const body = new ReadableStream<Uint8Array>({
          start(c) {
            init!.signal!.addEventListener("abort", () => c.error(new DOMException("aborted", "AbortError")));
          },
        });
        return new Response(body, { status: 503, headers: { "Content-Type": "application/json" } });
      },
    });
    await screen.findByText("Roof A");
    await attach(user, txt());
    await screen.findByText("Ready");
    await user.type(messageBox(), "Private question");
    await user.click(sendButton());
    await waitFor(() => expect(sends).toBe(1));
    await settle();

    await back(user);
    await settle();

    expectNothingHere();
    await forward(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
  });

  it("'the chat is gone' read after leaving does not move the page; text and file wait for the next new chat", async () => {
    const user = userEvent.setup();
    const core = chats();
    core.addChat("33333333-3333-4333-8333-333333333333", { title: "Car", model: "claude", messages: [savedMessage(5, "user", "Car Q"), savedMessage(6, "assistant", "Car A")] });
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);

    await back(user);
    core.deleted.add(ROOF);
    await held.refuse(404, "conversation_not_found");

    expectNothingHere();
    expect(screen.getByText("Garden A")).toBeInTheDocument();
    await openChat(user, "Car");
    expectNothingHere();
    await newChat(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
  });

  it("a first question refused after a saved chat was opened waits, with its file, in the next new chat", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat }, "new");
    await screen.findByTestId("chat-home");
    await sendPrivate(user, held.sent);

    await openChat(user, "Garden");
    await held.refuse(503, "attachment_context_failed");

    expectNothingHere();
    await newChat(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
  });

  it("a refusal read while an empty new chat is open puts text and file straight into it", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat }, "new");
    await screen.findByTestId("chat-home");
    await sendPrivate(user, held.sent);
    await openChat(user, "Garden");
    await newChat(user);

    await held.refuse(503, "attachment_context_failed");

    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("the same for a first question without a file", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat }, "new");
    await screen.findByTestId("chat-home");
    await sendPrivate(user, held.sent, false);

    await openChat(user, "Garden");
    await held.refuse(503, "llm_provider_unavailable");

    expectNothingHere();
    await newChat(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
  });

  it("a file does not follow into another chat, is not sent there, and is ready on return", async () => {
    const user = userEvent.setup();
    const core = chats();
    let finish: (a: ChatAttachment) => void = () => undefined;
    api.uploadChatAttachment.mockImplementation(() => new Promise<ChatAttachment>((resolve) => (finish = resolve)));
    renderPages({ core });
    await screen.findByText("Roof A");
    await attach(user, txt());

    await back(user);
    expect(chip()).toBeNull();
    await act(async () => finish(attachment()));
    expect(chip()).toBeNull();
    await user.type(messageBox(), "Weeds?");
    await user.click(sendButton());
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.attachment_ids).toBeUndefined();

    await forward(user);
    await screen.findByText("Ready");
    expect(chip()).not.toBeNull();
  });

  it("'the chat is gone' on the open chat takes text and file to the new chat, where they are sent", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    renderPages({ core });
    await screen.findByText("Roof A");
    await attach(user, txt());
    await screen.findByText("Ready");
    await user.type(messageBox(), "Private question");
    core.deleted.add(ROOF);

    await user.click(sendButton());

    await screen.findByTestId("chat-home");
    await waitFor(() => expect(chip()).not.toBeNull());
    expect(messageBox()).toHaveValue("Private question");
    await user.click(sendButton());
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect(core.chatBodies[1]!.conversation_id).not.toBe(ROOF);
    expect(core.chatBodies[1]!.attachment_ids).toEqual(["a1"]);
  });

  it("deleting the open chat takes its waiting file to the new chat", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    renderPages({ core });
    await screen.findByText("Roof A");
    await attach(user, txt());
    await screen.findByText("Ready");

    await user.click(await screen.findByRole("button", { name: "Actions for Roof" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete chat" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete chat" }));

    await screen.findByTestId("chat-home");
    await waitFor(() => expect(chip()).not.toBeNull());
  });

  it("a new chat's file stays for the new chat, and moves to it when it is saved", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment
      .mockResolvedValueOnce(attachment())
      .mockResolvedValueOnce(attachment({ attachment_id: "a2", filename: "second.txt" }));
    core.answer = { chunks: ["part"], mode: "hold" };
    // Core's first chunk waits, so a file can be added before the chat has its address.
    let name: () => void = () => undefined;
    renderPages(
      {
        core,
        chat: (init) =>
          new Promise<Response>((resolve) => {
            name = () => resolve(core.handle(new URL("/api/v1/chat/completions", "http://x"), init) as Response);
          }),
      },
      "new",
    );
    await screen.findByTestId("chat-home");
    await attach(user, txt());
    await screen.findByText("Ready");

    await newChat(user);
    expect(chip()).not.toBeNull();
    await openChat(user, "Garden");
    expect(chip()).toBeNull();
    await newChat(user);
    expect(chip()).not.toBeNull();

    await user.type(messageBox(), "First question");
    await user.click(sendButton());
    await attach(user, txt("second.txt"));
    await screen.findByRole("button", { name: "Remove second.txt" });
    await act(async () => name());
    await screen.findByText("part");
    expect(screen.getByRole("button", { name: "Remove second.txt" })).toBeInTheDocument();
    await openChat(user, "Garden");
    expect(screen.queryByRole("button", { name: "Remove second.txt" })).toBeNull();
    // It went with the saved chat, so a new chat does not have it.
    await newChat(user);
    expect(screen.queryByRole("button", { name: "Remove second.txt" })).toBeNull();
  });

  it("words typed while an answer runs are still there after another chat was opened", async () => {
    const user = userEvent.setup();
    const core = chats();
    core.answer = { chunks: ["part"], mode: "hold" };
    renderPages({ core });
    await screen.findByText("Roof A");
    await user.type(messageBox(), "First question");
    await persisted();
    await user.click(sendButton());
    await screen.findByText("part");
    await user.type(messageBox(), "Next thought");

    await back(user);
    await settle();
    expectNothingHere();
    await forward(user);

    await waitFor(() => expect(messageBox()).toHaveValue("Next thought"));
  });

  it("the draft of the words that were sent is still deleted", async () => {
    const user = userEvent.setup();
    const core = chats();
    renderPages({ core });
    await screen.findByText("Roof A");
    await user.type(messageBox(), "First question");
    await persisted();
    expect(await getDraft(makeChatDraftKey(ROOF))).toBe("First question");

    await user.click(sendButton());

    await waitFor(async () => expect(await getDraft(makeChatDraftKey(ROOF))).toBeUndefined());
  });

  it("a late refusal puts the question above words typed since", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);
    await user.type(messageBox(), "Newer words");

    await held.refuse(503, "attachment_context_failed");

    expect(messageBox()).toHaveValue("Private question\n\nNewer words");
    expect(chip()).not.toBeNull();
  });

  it("a joined text is in the draft too, not only the newer words", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);
    await user.type(messageBox(), "Newer words");

    await held.refuse(503, "attachment_context_failed"); // before the page's own draft write is due
    await persisted();

    expect(await getDraft(makeChatDraftKey(ROOF))).toBe("Private question\n\nNewer words");
  });

  it("a refused Regenerate adds nothing to words typed since", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await user.click(screen.getAllByRole("button", { name: "Regenerate" })[0]!);
    await waitFor(() => expect(held.sent).toHaveLength(1));
    await user.type(messageBox(), "Newer words");

    await held.refuse(409, "attachment_failed");

    expect(messageBox()).toHaveValue("Newer words");
  });

  it("an attachment_not_ready refusal does not send newer words by itself", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    api.getChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);
    await user.type(messageBox(), "Newer words");

    await held.refuse(409, "attachment_not_ready");
    await act(() => new Promise<void>((r) => setTimeout(r, 1200))); // the file reads again

    expect(messageBox()).toHaveValue("Private question\n\nNewer words");
    expect(held.sent).toHaveLength(1);
  });

  it("a late refusal of a question without a file leaves the newer draft alone", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, false);
    await user.type(messageBox(), "Newer words");
    await persisted();

    await held.refuse(503, "llm_provider_unavailable");

    expect(messageBox()).toHaveValue("Newer words");
    expect(await getDraft(makeChatDraftKey(ROOF))).toBe("Newer words");
  });

  it.each([
    ["with a file", true],
    ["without a file", false],
  ])("a refusal read after leaving keeps the newer words of that chat (%s)", async (_name, withFile) => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, withFile);
    await user.type(messageBox(), "Newer words");

    await back(user);
    await held.refuse(503, "attachment_context_failed");

    expectNothingHere();
    await forward(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question\n\nNewer words"));
  });

  it("a refusal does not overwrite what already waits for the next new chat", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat }, "new");
    await screen.findByTestId("chat-home");
    await sendPrivate(user, held.sent, false);
    await openChat(user, "Garden");
    await setDraft(makeChatDraftKey("next-new-chat:u1"), "Already waiting");

    await held.refuse(503, "llm_provider_unavailable");

    await newChat(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question\n\nAlready waiting"));
  });

  it("in StrictMode a refusal on the open chat still shows", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat }, "roof", true);
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);

    await held.refuse(503, "attachment_context_failed");

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(messageBox()).toHaveValue("Private question");
  });

  it("'the chat is gone' read after the chat page was closed does not bring it back", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, false);

    await press(user, "leave the chat page");
    core.deleted.add(ROOF);
    await held.refuse(404, "conversation_not_found");

    expect(screen.getByText("elsewhere")).toBeInTheDocument();
    expect(screen.queryByTestId("chat-home")).toBeNull();
  });

  it("a first question refused after the chat page was closed waits for the next new chat", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat }, "new");
    await screen.findByTestId("chat-home");
    await sendPrivate(user, held.sent, false);

    await press(user, "leave the chat page");
    await held.refuse(503, "llm_provider_unavailable");
    await press(user, "open the chat page");

    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
  });

  it("Retry sends nothing once another chat was opened during its read", async () => {
    const user = userEvent.setup();
    const core = chats();
    let gate: Promise<void> | undefined = undefined;
    let open: () => void = () => undefined;
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat, holdRead: (path) => (path.endsWith(ROOF) ? gate : undefined) });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, false);
    await held.refuse(503, "llm_provider_unavailable");

    gate = new Promise<void>((r) => (open = r));
    await user.click(await screen.findByRole("button", { name: "Retry" }));
    await openChat(user, "Garden");
    await act(async () => open());
    await settle();

    expect(held.sent).toHaveLength(1);
    expectNothingHere();
  });

  it("words that waited for the next new chat are used once, under the member's own key", async () => {
    const user = userEvent.setup();
    const core = chats();
    await setDraft(makeChatDraftKey("next-new-chat:u2"), "Somebody else's words");
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat }, "new");
    await screen.findByTestId("chat-home");
    await settle();
    expect(messageBox()).toHaveValue("");
    await sendPrivate(user, held.sent, false);
    await openChat(user, "Garden");
    await held.refuse(503, "llm_provider_unavailable");
    expect(await getDraft(makeChatDraftKey("next-new-chat:u1"))).toBe("Private question");

    await newChat(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    await user.clear(messageBox());
    await persisted();
    await openChat(user, "Garden");
    await newChat(user);
    await settle();

    expect(messageBox()).toHaveValue("");
  });

  it("a second Send in another chat, before the first is refused, does not change what comes back", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, false);

    await back(user);
    // The page is still busy with the first send, so this one waits in the box.
    await user.type(messageBox(), "Weeds?{Enter}");
    await held.refuse(503, "llm_provider_unavailable");

    expect(held.sent).toHaveLength(1);
    expect(messageBox()).toHaveValue("Weeds?");
    await forward(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
  });

  it("an edit refused after the chat was left shows nothing elsewhere and keeps the words", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await user.click(screen.getByRole("button", { name: "Edit" }));
    const edit = await screen.findByDisplayValue("Roof Q");
    await user.clear(edit);
    await user.type(edit, "Private question");
    await user.click(within(edit.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));
    await waitFor(() => expect(held.sent).toHaveLength(1));

    await back(user);
    await held.refuse(503, "conversation_store_unavailable");

    expectNothingHere();
    await forward(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
  });

  it("stale_history read after leaving does not read the open chat or show anything there", async () => {
    const user = userEvent.setup();
    const core = chats();
    const sent: unknown[] = [];
    let answer: (res: Response) => void = () => undefined;
    renderPages({
      core,
      chat: () => {
        sent.push(1);
        if (sent.length === 1) return json(503, { detail: { error: "llm_provider_unavailable" } });
        return new Promise<Response>((resolve) => (answer = resolve));
      },
    });
    await screen.findByText("Roof A");
    await user.type(messageBox(), "Private question");
    await user.click(sendButton());
    await user.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(sent).toHaveLength(2));
    await back(user);
    await settle();
    const reads = core.detailGets.length;

    await act(async () => answer(json(409, { detail: { error: "stale_history" } })));
    await settle();

    expect(core.detailGets.slice(reads).filter((u) => u.includes(GARDEN))).toEqual([]);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("Private question")).toBeNull();
    expect(messageBox()).toHaveValue("");
  });

  it("attachment_not_ready read after leaving shows nothing elsewhere; text and file wait in their own", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    api.getChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);

    await back(user);
    await held.refuse(409, "attachment_not_ready");

    expectNothingHere();
    await forward(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));
    expect(chip()).not.toBeNull();
    expect(held.sent).toHaveLength(1);
  });

  it("a second file waiting in a chat that turns out deleted goes to the new chat with the first", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment
      .mockResolvedValueOnce(attachment())
      .mockResolvedValueOnce(attachment({ attachment_id: "a2", filename: "second.txt" }));
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent);
    await attach(user, txt("second.txt"));
    await screen.findByRole("button", { name: "Remove second.txt" });

    await back(user);
    core.deleted.add(ROOF);
    await held.refuse(404, "conversation_not_found");
    await newChat(user);

    await screen.findByRole("button", { name: "Remove second.txt" });
    expect(chip()).not.toBeNull();
  });

  it("deleting a chat that is not open removes its waiting file", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    renderPages({ core });
    await screen.findByText("Roof A");
    await attach(user, txt());
    await screen.findByText("Ready");
    await back(user);

    await user.click(await screen.findByRole("button", { name: "Actions for Roof" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete chat" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete chat" }));

    await waitFor(() => expect(api.deleteChatAttachment).toHaveBeenCalledWith(expect.anything(), "a1"));
    await newChat(user);
    expect(chip()).toBeNull();
  });

  it.each([
    ["a question", false],
    ["a question with a file", true],
  ])("sign-out, then %s is refused: no draft", async (_, withFile) => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, withFile);

    await press(user, "leave the chat page");
    await settle();
    await clearAllDrafts();
    await held.refuse(503, "llm_provider_unavailable");

    expect(await draftOf(ROOF)).toBeUndefined();
  });

  it("the chat page closed, then the question is refused: the words stay in the draft", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, false);

    await press(user, "leave the chat page");
    await held.refuse(503, "llm_provider_unavailable");

    expect(await draftOf(ROOF)).toBe("Private question");
  });

  it("Core saves a lost question only after the looks: sending again uses the same id", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const sent: Array<Record<string, unknown>> = [];
    let late: RequestInit | undefined;
    renderPages({
      core,
      chat: (init) => {
        sent.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
        if (sent.length > 1) return core.handle(new URL("/api/v1/chat/completions", "http://x"), init) as Response;
        late = init;
        throw new TypeError("Failed to fetch");
      },
    });
    await screen.findByText("Roof A");
    await sendPrivate(user, sent);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"), slow);
    void core.handle(new URL("/api/v1/chat/completions", "http://x"), late);

    await user.click(sendButton());

    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[1]!.user_message_id).toBe(sent[0]!.user_message_id);
  });

  it.each([
    ["a question", false],
    ["a question with a file", true],
  ])("%s put back after leaving keeps its id, also after one in another chat", async (_, withFile) => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const held = silent(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, withFile);
    await back(user);
    await looked();
    await user.type(messageBox(), "Garden words");
    await user.click(sendButton());
    await waitFor(() => expect(held.sent).toHaveLength(2));
    await forward(user);
    await looked();
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));

    await user.click(sendButton());

    await waitFor(() => expect(held.sent).toHaveLength(3));
    expect(held.sent[2]!.user_message_id).toBe(held.sent[0]!.user_message_id);
  });

  it("a server error read after leaving: the question sent again from its draft keeps its id", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = heldRefusal(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, false);
    await back(user);
    await held.refuse(503, "llm_provider_unavailable");
    await forward(user);
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"));

    await user.click(sendButton());

    await waitFor(() => expect(held.sent).toHaveLength(2));
    expect(held.sent[1]!.user_message_id).toBe(held.sent[0]!.user_message_id);
  });

  it("back in the chat while it still looks: Retry is not offered, so nothing is sent and put back", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = silent(core);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    await sendPrivate(user, held.sent, false);

    await back(user);
    await forward(user);

    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    await waitFor(() => expect(messageBox()).toHaveValue("Private question"), slow);
    expect(held.sent).toHaveLength(1);
  });

  const LONG = "x".repeat(DRAFT_MAX_CHARS + 10);

  it("words longer than a draft holds leave no draft when Core saved them: connection lost", async () => {
    const user = userEvent.setup();
    const core = chats();
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const conn = lost(core);
    renderPages({ core, chat: conn.chat });
    await screen.findByText("Roof A");
    await attach(user, txt());
    await screen.findByText("Ready");
    fireEvent.change(messageBox(), { target: { value: LONG } });
    await user.click(sendButton());

    await screen.findByText("ok");
    await persisted();
    expect(await draftOf(ROOF)).toBeUndefined();
  });

  it("the same for a question without a file that Core saved", async () => {
    const user = userEvent.setup();
    const core = chats();
    const conn = lost(core);
    renderPages({ core, chat: conn.chat });
    await screen.findByText("Roof A");
    fireEvent.change(messageBox(), { target: { value: LONG } });
    await user.click(sendButton());

    await screen.findByText("ok");
    await persisted();
    expect(await draftOf(ROOF)).toBeUndefined();
  });

  it("the same when the chat page closed before Core named the turn", async () => {
    const user = userEvent.setup();
    const core = chats();
    const held = silent(core, true);
    renderPages({ core, chat: held.chat });
    await screen.findByText("Roof A");
    fireEvent.change(messageBox(), { target: { value: LONG } });
    await user.click(sendButton());
    await waitFor(() => expect(held.sent).toHaveLength(1));

    await press(user, "leave the chat page");
    await looked();

    expect(await draftOf(ROOF)).toBeUndefined();
  });
});
