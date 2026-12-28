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
    await screen.findByText("Ready", undefined, { timeout: 5000 });
    expect(core.chatBodies).toHaveLength(0);
    expect(screen.queryByText(/Waiting for/)).toBeNull();

    await user.click(screen.getByRole("button", { name: "history forward" }));
    await screen.findByText("First answer");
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
