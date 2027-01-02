// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — ChatPage end-to-end (component-level) smoke.
//
// Mounts the real ChatPage inside a real AuthProvider with an injected
// ApiClient whose `fetchImpl` is fully scripted so the test can drive:
//   - GET /api/v1/auth/refresh + /me (refresh-on-mount → authenticated)
//   - GET /api/v1/models (model picker hydrate)
//   - POST /api/v1/chat/completions (SSE stream of chat-completion chunks)
//
// Also verifies the user-visible behaviour parent plan §"Pass 1.2 item 7"
// pinned: streaming tokens render incrementally, `[DONE]` finalises the
// bubble, the wire-literal 503 `llm_provider_key_missing` becomes a
// human-readable error in the UI.
//
// LUM-994 (chats saved on the server): Core saves every turn, so the page shows the
// saved chat and the turn being sent. `FakeChatCore` (tests/helpers) answers the
// conversation routes the way Core does, including its refusals (404, 409). What is
// NOT asserted here, because Core computes it and pytest proves it: the order of a
// chat, the list order and paging, titles, when a summary appears, and entity counts.
// The body this page sends is pinned against tests/fixtures/chat-turn-body.json, the
// file test_web_turn_body_contract (pytest) posts through the real route.
//
// LUM-853: the empty-library state is client logic (thread empty AND the caller's document list
// loaded with zero rows), so Vitest is its layer; the signed-in -> offer join is test 14
// (signed-in member + empty library); the server inputs are pinned by test 13 in
// orchestrator/tests/test_me_onboarding_routes.py. The first-admin boot states are pinned in
// tests/auth/setupBoot.test.tsx (LUM-981).

import { SidebarSlotHarness } from "../../helpers/sidebarSlotHarness";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { Route, Routes, useLocation } from "react-router-dom";
import { REST_DELAY_MS } from "../../../src/components/ChatComposer";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import type { DocumentSummary } from "../../../src/api/documents";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { help } from "../../../src/copy/help";
import {
  CHAT_DELETED_COPY,
  ChatPage,
  STALE_HISTORY_COPY,
  humaniseChatError,
} from "../../../src/features/chat/ChatPage";
import { getLastOpenConversationId, setLastOpenConversationId } from "../../../src/features/chat/useConversations";
import * as drafts from "../../../src/pwa/drafts";
import { getDraft, makeChatDraftKey } from "../../../src/pwa/drafts";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { FakeChatCore, savedMessage } from "../../helpers/fakeChatCore";
import type { ConversationMessage } from "../../../src/api/conversations";
import type { ModelDownload } from "../../../src/api/setup";
import { CHAT_MODEL_DOWNLOADING_COPY, EMPTY_ANSWER_COPY } from "../../../src/features/chat/chatErrors";

// LUM-1009 D15a: the page reads the start-up model download; a test sets what it should say.
const modelDownload = { value: null as ModelDownload | null };
vi.mock("../../../src/features/setup/useModelDownload", () => ({
  useModelDownload: () => modelDownload.value,
}));

// LUM-1014: the export saves through this helper; a test reads what it was given.
const downloaded: Array<{ blob: Blob; name: string }> = [];
vi.mock("../../../src/lib/downloadBlob", () => ({
  downloadBlob: (blob: Blob, name: string) => {
    downloaded.push({ blob, name });
  },
}));

// LUM-886: this suite mounts a real AuthProvider; mark the device as already reconciled so the
// first-sign-in wipe does not remove the view's own queries.
beforeEach(() => {
  seedSignedInDevice("u1");
  modelDownload.value = null;
  downloaded.length = 0;
});

const origGetDraft = drafts.getDraft;

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function loginResponse() {
  return jsonResponse(200, {
    access_token: "ax-1",
    token_type: "bearer",
    expires_in: 900,
    user: { id: "u1", email: "alice@home.lan", role: "user" },
  });
}

function modelsResponse() {
  return jsonResponse(200, {
    models: [
      { id: "claude", label: "Claude", is_local: false, enabled: true, provider: "anthropic" },
      { id: "ollama-mistral", label: "Ollama (mistral)", is_local: true, enabled: true, provider: "ollama" },
    ],
  });
}

function wowStateResponse() {
  return jsonResponse(200, {
    entities_ready: false,
    top_entities: [],
    wow_dismissed_at: null,
    onboarding_completed_at: "2026-01-01T00:00:00Z",
  });
}

function sseChunk(content: string, finish: "stop" | null = null): string {
  const payload = {
    id: "chatcmpl-lumogis",
    object: "chat.completion.chunk",
    created: 1_700_000_000,
    model: "claude",
    choices: [
      {
        index: 0,
        delta: content === "" ? {} : { content },
        finish_reason: finish,
      },
    ],
  };
  return `data: ${JSON.stringify(payload)}\n\n`;
}

function sseStreamFrom(parts: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const p of parts) controller.enqueue(encoder.encode(p));
      controller.close();
    },
  });
}

function sseResponse(stream: ReadableStream<Uint8Array>): Response {
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

const oneDoc: DocumentSummary = {
  document_id: 1,
  in_flight_job_id: null,
  display_name: "notes.md",
  file_path: "/library/notes.md",
  file_type: ".md",
  chunk_count: 3,
  entity_count: 0,
  scope: "personal",
  status: "indexed",
  indexed_at: "2026-11-01T00:00:00Z",
  error_message: null,
};

function documentsResponse(docs: DocumentSummary[]): Response {
  return jsonResponse(200, { documents: docs });
}

interface RouterCfg {
  refresh?: () => Response;
  me?: (init?: RequestInit) => Response;
  documents?: () => Response | Promise<Response>;
  wow?: () => Response;
  models?: () => Response;
  privacy?: () => Response;
  /** `GET /api/v1/me/instructions` (LUM-1018); off by default. */
  instructions?: () => Response;
  /** `GET /api/v1/projects` (LUM-1040): the member's projects; none by default. */
  projects?: Array<Record<string, unknown>>;
  chat?: (init?: RequestInit) => Response | Promise<Response>;
  /** Core's saved-chat routes (list, detail, summarise, continue, the chat turn). */
  core?: FakeChatCore;
  /** `POST /api/v1/chat/followups` (LUM-1041); empty by default. */
  followups?: (init?: RequestInit) => Response | Promise<Response>;
  /** `GET /api/v1/me/online-activity` (LUM-1038); a request without it fails, as before. */
  online?: () => Response;
  /** `GET /api/v1/conversations/search` (LUM-1049); no matches by default. */
  search?: (url: URL) => Response;
}

function buildClientWithSpy(cfg: RouterCfg = {}): {
  client: ApiClient;
  fetchImpl: MockInstance<(input: RequestInfo, init?: RequestInit) => Promise<Response>>;
} {
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/auth/refresh")) return (cfg.refresh ?? loginResponse)();
    if (url.includes("/auth/me"))
      return (cfg.me ?? (() => jsonResponse(200, { id: "u1", email: "alice@home.lan", role: "user" })))(init);
    if (new URL(url, "http://x").pathname === "/api/v1/documents")
      return (cfg.documents ?? (() => documentsResponse([oneDoc])))();
    if (url.endsWith("/api/v1/models")) return (cfg.models ?? modelsResponse)();
    if (url.includes("/api/v1/me/privacy-mode"))
      return (
        cfg.privacy ??
        (() =>
          jsonResponse(200, {
            instance: { privacy_mode: "local_only", privacy_effective: "local_only" },
            user_restriction: "inherit",
            privacy_effective: "local_only",
            choices: ["local_only"],
          }))
      )();
    if (url.includes("/api/v1/me/instructions"))
      return (
        cfg.instructions ??
        (() =>
          jsonResponse(200, {
            about_you: "",
            answer_style: "",
            enabled: true,
            active: false,
            limits: { about_you: 1000, answer_style: 1000 },
            updated_at: null,
          }))
      )();
    if (url.includes("/api/v1/me/wow-state")) return (cfg.wow ?? wowStateResponse)();
    if (url.includes("/api/v1/me/online-activity") && cfg.online !== undefined) return cfg.online();
    if (url.endsWith("/api/v1/chat/followups"))
      return (cfg.followups ?? (() => jsonResponse(200, { suggestions: [], skipped: null })))(init);
    if (new URL(url, "http://x").pathname === "/api/v1/conversations/search")
      return (cfg.search ?? (() => jsonResponse(200, { results: [], next_cursor: null })))(new URL(url, "http://x"));
    // The chat list reads Core on mount; an empty list keeps the sidebar out of its error state.
    const core = cfg.core;
    if (core !== undefined && !(cfg.chat !== undefined && url.endsWith("/api/v1/chat/completions"))) {
      const answered = core.handle(new URL(url, "http://x"), init);
      if (answered !== undefined) return answered;
    }
    if (new URL(url, "http://x").pathname === "/api/v1/projects")
      return jsonResponse(200, { projects: cfg.projects ?? [] });
    if (new URL(url, "http://x").pathname === "/api/v1/conversations") return jsonResponse(200, { conversations: [] });
    if (url.endsWith("/api/v1/chat/completions"))
      return (cfg.chat ?? (() => sseResponse(sseStreamFrom([sseChunk("ok", "stop"), "data: [DONE]\n\n"]))))(init);
    throw new Error(`unexpected fetch: ${url}`);
  });
  return { client: new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch }), fetchImpl };
}

function buildClient(cfg: RouterCfg = {}): ApiClient {
  return buildClientWithSpy(cfg).client;
}

/** Shows where the router is, so a test can see the page navigate. */
function LocationProbe(): JSX.Element {
  const location = useLocation();
  return (
    <output data-testid="location" data-state={JSON.stringify(location.state ?? null)}>
      {location.pathname}
      {location.search}
    </output>
  );
}

function renderChat(
  client: ApiClient,
  tokens = new AccessTokenStore(),
  entry: { path?: string; state?: unknown } = {},
) {
  return renderWithRouter(
    <AuthProvider client={client} tokens={tokens}>
      {/* LUM-1048: the chat list lives in the shell's sidebar slot. */}
      <SidebarSlotHarness>
        <Routes>
          <Route path="/chat/temporary" element={<ChatPage key="temporary" temporary />} />
          <Route path="/chat/:conversationId?" element={<ChatPage key="saved" />} />
        </Routes>
      </SidebarSlotHarness>
      <LocationProbe />
    </AuthProvider>,
    { initialEntries: [{ pathname: "/chat", ...(entry.path ? parseEntry(entry.path) : {}), state: entry.state }] },
  );
}

function parseEntry(path: string): { pathname: string; search?: string } {
  const [pathname, search] = path.split("?");
  return { pathname: pathname!, ...(search ? { search: `?${search}` } : {}) };
}

const here = (): string => screen.getByTestId("location").textContent ?? "";
const hereState = (): unknown => JSON.parse(screen.getByTestId("location").getAttribute("data-state") ?? "null");

let originalFetch: typeof fetch;
beforeEach(async () => {
  originalFetch = globalThis.fetch;
  globalThis.sessionStorage.clear();
  setLastOpenConversationId(null);
  await clear();
});
afterEach(() => {
  globalThis.fetch = originalFetch;
  vi.restoreAllMocks();
});

describe("humaniseChatError", () => {
  it("maps wire literals to user-facing copy", () => {
    expect(humaniseChatError(503, "llm_provider_key_missing")).toMatch(/Settings/);
    expect(humaniseChatError(503, "llm_provider_unavailable")).toMatch(/unavailable/);
    expect(humaniseChatError(400, "last_message_must_be_user")).toMatch(/last message/i);
    expect(humaniseChatError(400, "system_message_position")).toMatch(/System messages/);
    expect(humaniseChatError(400, "invalid_model:claude-7")).toBe(
      "This chat used a model that is no longer here. Pick another one below.",
    );
    expect(humaniseChatError(503, "no_local_model")).toBe(
      "No AI model can answer yet. An admin can set one up in Settings → AI models. An online AI key alone isn't enough: online AI must also be allowed in Settings → Privacy.",
    );
    expect(humaniseChatError(503, "kept_local_needs_local_model")).toBe(
      "This chat holds something that stays on this computer, and there is no AI model here to read it. Start a new chat, or pick an online model yourself.",
    );
    expect(humaniseChatError(503, "local_ai_unreachable")).toBe(
      "Lumogis can't reach the AI on this computer right now. Try again in a minute, or pick an online model yourself.",
    );
    expect(humaniseChatError(401, "")).toMatch(/sign in/i);
  });
});

const CHAT_ID = "11111111-1111-4111-8111-111111111111";
const CORE_NOW_ISO = "2026-11-23T10:00:00Z";
const OTHER_ID = "22222222-2222-4222-8222-222222222222";

async function sendText(user: ReturnType<typeof userEvent.setup>, text: string): Promise<void> {
  await user.type(screen.getByLabelText(/^message$/i), text);
  await user.click(screen.getByRole("button", { name: /send/i }));
}

describe("ChatPage — render + send", () => {
  it("LUM-993: an empty chat is the Chat home — one heading, with the composer and model chip inside it", async () => {
    const client = buildClient();
    const tokens = new AccessTokenStore();
    renderChat(client, tokens);
    const home = await screen.findByTestId("chat-home");
    expect(within(home).getByRole("heading", { level: 1, name: "What can I help you with?" })).toBeInTheDocument();
    expect(within(home).getByLabelText(/^message$/i)).toBeInTheDocument();
    expect(within(home).getByRole("button", { name: "Send" })).toBeDisabled();
    expect(await within(home).findByRole("combobox", { name: "Model" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("LUM-1018 (W14): the footer says the personal instructions are on, only when they are", async () => {
    const on = () =>
      jsonResponse(200, {
        about_you: "a",
        answer_style: "Be brief",
        enabled: true,
        active: true,
        limits: { about_you: 1000, answer_style: 1000 },
        updated_at: null,
      });
    renderChat(buildClient({ instructions: on }), new AccessTokenStore());
    expect(await screen.findByTestId("personal-instructions-hint")).toHaveTextContent(
      "Your personal instructions are on.",
    );
    expect(screen.getByRole("link", { name: "Change" })).toHaveAttribute("href", "/settings/instructions");
  });

  it("LUM-1018 (W14): no hint while they are off", async () => {
    renderChat(buildClient(), new AccessTokenStore());
    await screen.findByTestId("chat-home");
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId("personal-instructions-hint")).toBeNull();
  });

  it("LUM-1015: the transcript is a plain region, not a live region; an announcer says each finished answer once", async () => {
    const client = buildClient();
    const tokens = new AccessTokenStore();
    renderChat(client, tokens);
    await waitFor(() => {
      expect(screen.getByTestId("chat-page")).toBeInTheDocument();
    });
    const transcript = screen.getByLabelText(/conversation transcript/i);
    expect(transcript).toHaveAttribute("role", "region");
    expect(transcript).not.toHaveAttribute("aria-live");
    expect(transcript).toHaveAttribute("aria-busy", "false");
    expect(screen.getByTestId("chat-announcer")).toHaveAttribute("aria-live", "polite");
  });

  it("hydrates the model picker and streams a response", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["Hel", "lo", "!"] };
    renderChat(buildClient({ core }));

    await waitFor(() => {
      expect(screen.getByLabelText(/model$/i)).toBeInTheDocument();
    });

    await sendText(user, "Hi");

    await waitFor(() => {
      const bubbles = screen.getAllByLabelText(/assistant message/i);
      expect(bubbles[0]).toHaveTextContent("Hello!");
    });

    expect(screen.getByLabelText(/user message/i)).toHaveTextContent("Hi");
    expect(screen.queryByRole("button", { name: /stop/i })).not.toBeInTheDocument();
  });

  it("names the documents an answer drew on under it (LUM-308)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    // Core sends the citations on the first chunk, as stream_completion does.
    core.answer = {
      chunks: ["14 March 2028."],
      citations: [
        { chunk_index: 0, file_path: "/workspace/uploads/u/793df19f88a64bba9137da1f189206c5_boiler-invoice.pdf", score: 0.9, score_kind: "bi_encoder" },
        { chunk_index: 1, file_path: "/workspace/uploads/u/793df19f88a64bba9137da1f189206c5_boiler-invoice.pdf", score: 0.8, score_kind: "bi_encoder" },
      ],
    };
    renderChat(buildClient({ core }));
    await waitFor(() => expect(screen.getByLabelText(/model$/i)).toBeInTheDocument());
    await sendText(user, "When does the boiler warranty run out?");
    const sources = await screen.findByTestId("chat-sources");
    expect(sources).toHaveTextContent("Looked at:");
    expect(sources).toHaveTextContent("boiler-invoice.pdf");
    expect(sources.textContent?.match(/boiler-invoice\.pdf/g)).toHaveLength(1);
  });

  it("shows no Looked at line when the answer used no documents", async () => {
    const user = userEvent.setup();
    renderChat(buildClient({ core: new FakeChatCore() }));
    await waitFor(() => expect(screen.getByLabelText(/model$/i)).toBeInTheDocument());
    await sendText(user, "Hi");
    await waitFor(() => expect(screen.getAllByLabelText(/assistant message/i)[0]).toHaveTextContent("ok"));
    expect(screen.queryByTestId("chat-sources")).not.toBeInTheDocument();
  });

  it("LUM-876: shows the loading status while waiting, then drops it from the answer", async () => {
    const user = userEvent.setup();
    const encoder = new TextEncoder();
    let push: (part: string) => void = () => undefined;
    let close: () => void = () => undefined;
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        push = (part) => controller.enqueue(encoder.encode(part));
        close = () => controller.close();
      },
    });
    const statusChunk = JSON.parse(sseChunk("").slice("data: ".length)) as Record<string, unknown>;
    statusChunk.lumogis = {
      status: { code: "local_model_loading", message: "Loading model on your machine…" },
    };
    const client = buildClient({ chat: () => sseResponse(body) });

    renderChat(client);
    await waitFor(() => {
      expect(screen.getByLabelText(/model$/i)).toBeInTheDocument();
    });
    await sendText(user, "Hi");

    act(() => {
      push(sseChunk(""));
      push(`data: ${JSON.stringify(statusChunk)}\n\n`);
    });
    await waitFor(() => {
      expect(screen.getByTestId("chat-stream-status")).toHaveTextContent(/Loading model/);
    });

    act(() => {
      push(sseChunk("Hello!", "stop"));
      push("data: [DONE]\n\n");
      close();
    });
    await waitFor(() => {
      expect(screen.getAllByLabelText(/assistant message/i)[0]).toHaveTextContent("Hello!");
    });
    expect(screen.queryByTestId("chat-stream-status")).not.toBeInTheDocument();
    expect(screen.getAllByLabelText(/assistant message/i)[0]).not.toHaveTextContent(/Loading model/);
    expect(JSON.stringify({ ...sessionStorage }) + JSON.stringify({ ...localStorage })).not.toMatch(/Loading model/);
  });

  it("a request refused before anything is saved shows the error; the question stays as Not sent with Retry and the text stays in the draft (LUM-1015)", async () => {
    const user = userEvent.setup();
    const client = buildClient({
      chat: () =>
        jsonResponse(503, { detail: { error: "llm_provider_key_missing", model: "claude" } }),
    });

    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));

    await sendText(user, "Hello?");

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(/Settings/i);
    });
    const composer = screen.getByLabelText(/^message$/i) as HTMLTextAreaElement;
    expect(composer.value).toBe(""); // not refilled: Retry resends the same question id
    expect(screen.getByLabelText(/user message/i)).toHaveTextContent("Hello?");
    expect(screen.getByText("Not sent")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.queryByLabelText(/assistant message/i)).not.toBeInTheDocument();
  });

  it("shows a Stop button while streaming; Stop keeps the partial answer, saves nothing back to the composer", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["partial-"], mode: "hold" };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));

    await sendText(user, "Long answer please");

    const stop = await screen.findByRole("button", { name: /stop/i });
    await waitFor(() => {
      expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent("partial-");
    });

    await user.click(stop);

    // The partial text stays, with one "Stopped" line, and the composer is NOT refilled:
    // the question is already saved, so a resend would duplicate it.
    await waitFor(() => {
      expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent(/partial-.*Stopped/s);
    });
    expect(screen.getAllByLabelText(/assistant message/i)).toHaveLength(1);
    expect(screen.getByLabelText(/user message/i)).toHaveTextContent("Long answer please");
    const composerAfterStop = screen.getByLabelText(/^message$/i) as HTMLTextAreaElement;
    expect(composerAfterStop.value).toBe("");
  });

  it("falls back to a default model when /api/v1/models errors and offers a Retry", async () => {
    const client = buildClient({
      models: () => jsonResponse(503, { detail: "models_unavailable" }),
    });

    renderChat(client);

    await waitFor(() => {
      expect(screen.getByText(/couldn't load the models/i)).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: /retry/i })).toBeInTheDocument();
    // Sanity: the rest of the chat surface is still visible.
    const box = screen.getByLabelText(/^message$/i);
    expect(box).toBeInTheDocument();
    // LUM-1047 fix pass: the error keeps the phone composer open, so it shows without a tap.
    // The page focuses the box on load; take focus away and wait past the close delay.
    act(() => box.blur());
    await act(() => new Promise((r) => setTimeout(r, REST_DELAY_MS + 50)));
    expect(box).not.toHaveFocus();
    expect(box.closest("form")).toHaveAttribute("data-state", "open");
  });

  it("LUM-1047 fix pass (E1): the composer keeps its node and its focus across the first send", async () => {
    const user = userEvent.setup();
    renderChat(buildClient({ core: new FakeChatCore() }));
    await screen.findByTestId("chat-home");
    await waitFor(() => expect(screen.getByLabelText(/model$/i)).toBeInTheDocument());
    const box = screen.getByLabelText(/^message$/i);
    box.focus();
    await sendText(user, "Hello");
    await screen.findByLabelText(/user message/i);
    expect(screen.queryByTestId("chat-home")).toBeNull();
    // Same DOM node (one mount), so the phone keyboard would stay up.
    expect(screen.getByLabelText(/^message$/i)).toBe(box);
    expect(document.activeElement).toBe(box);
  });

  it("Phase 3C: does not overwrite the composer if the user types while a draft hydrate is still in flight", async () => {
    const user = userEvent.setup();
    const getDraftSpy = vi.spyOn(drafts, "getDraft");
    let hydrateCalls = 0;
    getDraftSpy.mockImplementation(async (...args) => {
      hydrateCalls += 1;
      if (hydrateCalls === 1) {
        return origGetDraft(...args);
      }
      await new Promise((r) => setTimeout(r, 400));
      return "";
    });

    renderChat(buildClient());
    await waitFor(() => screen.getByLabelText(/model$/i));

    await user.click(screen.getByRole("button", { name: /^New chat$/i }));
    const textarea = screen.getByLabelText(/^message$/i);
    await user.type(textarea, "typed before idb");

    await act(async () => {
      await new Promise((r) => setTimeout(r, 450));
    });

    expect((textarea as HTMLTextAreaElement).value).toBe("typed before idb");

    getDraftSpy.mockRestore();
  });

  it("Phase 3C: persists composer text to IndexedDB per chat while typing (debounced) and clears the draft after a successful stream", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Earlier"), savedMessage(2, "assistant", "Reply")] });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Reply");

    await user.type(screen.getByLabelText(/^message$/i), "Hi draft");
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 450));
    });
    expect(await getDraft(makeChatDraftKey(CHAT_ID))).toBe("Hi draft");

    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => {
      expect(screen.getAllByLabelText(/assistant message/i)[1]).toHaveTextContent(/ok/i);
    });
    await waitFor(async () => {
      expect(await getDraft(makeChatDraftKey(CHAT_ID))).toBeUndefined();
    });
  });

  it("Phase 3E: disables send offline, keeps composer text, blocks submit until online", async () => {
    const user = userEvent.setup();
    const client = buildClient({
      chat: () => {
        throw new Error("POST /chat must not fire while offline");
      },
    });

    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));

    await user.type(screen.getByLabelText(/^message$/i), "offline draft holds");

    await act(async () => {
      Object.defineProperty(navigator, "onLine", { value: false, writable: true, configurable: true });
      window.dispatchEvent(new Event("offline"));
    });

    const sendBtn = screen.getByRole("button", { name: /send/i });
    await waitFor(() => expect(sendBtn).toBeDisabled());
    const ta = screen.getByLabelText(/^message$/i) as HTMLTextAreaElement;
    expect(ta.value).toBe("offline draft holds");

    const form = ta.closest("form");
    expect(form).toBeTruthy();
    await user.click(sendBtn);

    fireEvent.submit(form!);

    await act(async () => {
      Object.defineProperty(navigator, "onLine", { value: true, writable: true, configurable: true });
      window.dispatchEvent(new Event("online"));
    });
  });
});

describe("ChatPage — saved chats (LUM-994): the turn it sends", () => {
  it("sends exactly the body the server contract pins: the fixture's keys and value types", async () => {
    const user = userEvent.setup();
    const fixture = JSON.parse(
      readFileSync(resolve(process.cwd(), "tests/fixtures/chat-turn-body.json"), "utf8"),
    ) as Record<string, unknown> & { messages: Array<{ role: string; content: string }> };
    const core = new FakeChatCore();
    const first = savedMessage(1, "user", fixture.messages[0]!.content);
    const second = savedMessage(2, "assistant", fixture.messages[1]!.content);
    core.addChat(fixture.conversation_id as string, { messages: [first, second] });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${fixture.conversation_id as string}` });
    await screen.findByText(fixture.messages[1]!.content);

    await sendText(user, fixture.messages[2]!.content);
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    const body = core.chatBodies[0]!;

    expect(Object.keys(body).sort()).toEqual(Object.keys(fixture).sort());
    for (const key of Object.keys(fixture)) {
      expect(typeof body[key], `type of ${key}`).toBe(typeof fixture[key]);
      expect(Array.isArray(body[key]), `array-ness of ${key}`).toBe(Array.isArray(fixture[key]));
    }
    expect(body.messages).toEqual(fixture.messages);
    expect(body.stream).toBe(true);
    expect(body.conversation_id).toBe(fixture.conversation_id);
    // The newest saved message the page knew, and a fresh id for the question.
    expect(body.after_message_id).toBe(second.message_id);
    expect(body.user_message_id).not.toBe(fixture.user_message_id);
  });

  it("a new chat sends a minted id and a null after_message_id, then moves to /chat/<id> and is listed", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    const listBefore = core.listGets;
    expect(here()).toBe("/chat");

    await sendText(user, "First question");

    await waitFor(() => expect(here()).toMatch(/^\/chat\/[0-9a-f-]{36}$/));
    const body = core.chatBodies[0]!;
    expect("after_message_id" in body).toBe(true);
    expect(body.after_message_id).toBeNull();
    expect(here()).toBe(`/chat/${body.conversation_id as string}`);
    expect(getLastOpenConversationId()).toBe(body.conversation_id);
    await waitFor(() => expect(core.listGets).toBeGreaterThan(listBefore));
    // The page did not change chats on the way: the answer is still on screen.
    await waitFor(() => expect(screen.getAllByLabelText(/assistant message/i)[0]).toHaveTextContent("ok"));
  });

  it("after a turn, no transcript is in sessionStorage or localStorage", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["SECRET-ANSWER-TEXT"] };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));

    await sendText(user, "SECRET-QUESTION-TEXT");
    await waitFor(() => expect(screen.getAllByLabelText(/assistant message/i)[0]).toHaveTextContent("SECRET-ANSWER-TEXT"));

    const dump = JSON.stringify({ ...sessionStorage }) + JSON.stringify({ ...localStorage });
    expect(dump).not.toContain("SECRET-QUESTION-TEXT");
    expect(dump).not.toContain("SECRET-ANSWER-TEXT");
    expect(sessionStorage.getItem("lumogis-chat-threads")).toBeNull();
  });

  it("230 saved messages: the wire is exactly the last 200, ending with the question", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    const rows = Array.from({ length: 230 }, (_, i) =>
      savedMessage(i + 1, i % 2 === 0 ? "user" : "assistant", `m${i + 1}`),
    );
    core.addChat(CHAT_ID, { messages: rows });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("m230");

    await sendText(user, "the question");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));

    const wire = core.chatBodies[0]!.messages as Array<{ role: string; content: string }>;
    expect(wire).toHaveLength(200);
    expect(wire[wire.length - 1]).toEqual({ role: "user", content: "the question" });
    expect(wire[0]!.content).toBe("m32");
    expect(core.chatBodies[0]!.after_message_id).toBe(rows[229]!.message_id);
    // LUM-1047: each of the 115 answers now mounts a "More actions" menu, which jsdom renders
    // slowly (about 15 ms each); a real browser does not. The longer limit is for jsdom only.
  }, 20_000);

  it("an answer that is not complete (stopped, error, empty) and an empty row are not sent back to the model", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "Q1"),
        savedMessage(2, "assistant", "A1 fine"),
        savedMessage(3, "user", "Q2"),
        savedMessage(4, "assistant", "half an answ", { status: "stopped" }),
        savedMessage(5, "user", "Q3"),
        savedMessage(6, "assistant", "Something went wrong.", { status: "error" }),
        savedMessage(7, "user", "Q4"),
        savedMessage(8, "assistant", "   "),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Q4");

    await sendText(user, "Q5");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));

    expect((core.chatBodies[0]!.messages as Array<{ content: string }>).map((m) => m.content)).toEqual([
      "Q1",
      "A1 fine",
      "Q2",
      "Q3",
      "Q4",
      "Q5",
    ]);
  });
});

describe("ChatPage — saved chats (LUM-994): what Core refuses", () => {
  it("404 on send: the chat was deleted — closes it, says so, forgets it, gives the text back", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Earlier"), savedMessage(2, "assistant", "Reply")] });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Reply");
    expect(getLastOpenConversationId()).toBe(CHAT_ID);
    // Deleted on another device while this tab was open.
    core.deleted.add(CHAT_ID);

    await sendText(user, "Are you still there?");

    expect(await screen.findByRole("alert")).toHaveTextContent(CHAT_DELETED_COPY);
    expect(CHAT_DELETED_COPY).toBe("This chat was deleted.");
    await waitFor(() => expect(here()).toBe("/chat"));
    expect(getLastOpenConversationId()).toBeNull();
    await waitFor(() => expect((screen.getByLabelText(/^message$/i) as HTMLTextAreaElement).value).toBe("Are you still there?"));
    expect(screen.queryByText("Reply")).not.toBeInTheDocument();
  });

  it("a chat that is gone when it is opened: 'This chat was deleted.' and the open-chat id is cleared", async () => {
    const core = new FakeChatCore();
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });

    expect(await screen.findByRole("alert")).toHaveTextContent("This chat was deleted.");
    await waitFor(() => expect(here()).toBe("/chat"));
    expect(getLastOpenConversationId()).toBeNull();
  });

  it("409 stale_history: refetches the chat, says the chat changed on another device, and Retry resends the same question from the new messages", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Earlier"), savedMessage(2, "assistant", "Reply")] });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Reply");
    // Another device sent a turn this tab has not seen.
    core.chats.get(CHAT_ID)!.messages.push(
      savedMessage(3, "user", "Asked on the phone"),
      savedMessage(4, "assistant", "Answered on the phone"),
    );
    const readsBefore = core.detailGets.length;

    await sendText(user, "My question");

    expect(await screen.findByRole("alert")).toHaveTextContent(STALE_HISTORY_COPY);
    expect(STALE_HISTORY_COPY).toBe("This chat changed on another device. Check the new messages, then send again.");
    // The new messages are on screen, and our unsent question waits with Retry.
    expect(await screen.findByText("Answered on the phone")).toBeInTheDocument();
    expect(core.detailGets.length).toBeGreaterThan(readsBefore);
    expect(screen.getByText("Not sent")).toBeInTheDocument();

    // Retry, from the new messages: the SAME user_message_id, a fresh after_message_id.
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect(core.chatBodies[1]!.after_message_id).toBe(savedMessage(4, "assistant", "").message_id);
    expect(core.chatBodies[1]!.user_message_id).toBe(core.chatBodies[0]!.user_message_id);
  });

  it("409 duplicate_message_id: refetches the chat and shows no error", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Earlier"), savedMessage(2, "assistant", "Reply")] });
    renderChat(
      buildClient({
        core,
        chat: () => jsonResponse(409, { detail: { error: "duplicate_message_id" } }),
      }),
      undefined,
      { path: `/chat/${CHAT_ID}` },
    );
    await screen.findByText("Reply");
    const readsBefore = core.detailGets.length;

    await sendText(user, "Double click");

    await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(readsBefore));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("503 conversation_store_unavailable: nothing was saved — a plain message, the question waits with Retry", async () => {
    const user = userEvent.setup();
    renderChat(
      buildClient({
        chat: () => jsonResponse(503, { detail: { error: "conversation_store_unavailable" } }),
      }),
    );
    await waitFor(() => screen.getByLabelText(/model$/i));

    await sendText(user, "Save me");

    expect(await screen.findByRole("alert")).toHaveTextContent("Lumogis could not save this chat right now. Try again.");
    expect((screen.getByLabelText(/^message$/i) as HTMLTextAreaElement).value).toBe("");
    expect(screen.getByLabelText(/user message/i)).toHaveTextContent("Save me");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});

describe("ChatPage — saved chats (LUM-994): Stop and stream errors", () => {
  it("after Stop, a refetch that still shows the answer streaming keeps the partial text; the saved 'stopped' answer then replaces it", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["partial-"], mode: "hold" };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Long answer please");
    await waitFor(() => expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent("partial-"));
    const chatId = core.chatBodies[0]!.conversation_id as string;

    await user.click(await screen.findByRole("button", { name: /stop/i }));

    // Core's finaliser has not run yet: the refetch(es) show the answer streaming and empty.
    await waitFor(() => expect(core.detailGets.length).toBeGreaterThanOrEqual(2));
    for (const bubble of screen.getAllByLabelText(/assistant message/i)) expect(bubble).toHaveTextContent("partial-");
    expect(screen.getAllByLabelText(/assistant message/i)).toHaveLength(1);

    // The finaliser lands: the next refetch on the backoff shows the saved text.
    core.finalize(chatId, "stopped", "partial-text, as saved");
    await waitFor(
      () => expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent("partial-text, as saved"),
      { timeout: 6000 },
    );
    const bubble = screen.getByLabelText(/assistant message/i);
    expect(bubble).toHaveAttribute("data-status", "stopped");
    expect(bubble).toHaveTextContent("Stopped");
    expect(screen.getAllByLabelText(/assistant message/i)).toHaveLength(1);
  });

  it("sending right after Stop, before the refetch lands, is after the in-flight answer (no 409)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["partial-"], mode: "hold" };
    // The refetch has not caught up: it reads the chat as empty.
    core.detailMode = "stale";
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "First question");
    await waitFor(() => expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent("partial-"));
    const chatId = core.chatBodies[0]!.conversation_id as string;
    const firstAnswerId = core.chats.get(chatId)!.messages[1]!.message_id;
    await user.click(await screen.findByRole("button", { name: /stop/i }));
    await waitFor(() => expect(screen.queryByRole("button", { name: /stop/i })).not.toBeInTheDocument());

    core.answer = { chunks: ["second"] };
    await sendText(user, "Second question");

    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect(core.chatBodies[1]!.after_message_id).toBe(firstAnswerId);
    // The stopped answer is not sent back to the model; its question is.
    expect((core.chatBodies[1]!.messages as Array<{ content: string }>).map((m) => m.content)).toEqual([
      "First question",
      "Second question",
    ]);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("a stream that breaks after Core saved the question keeps the turn and does not refill the composer", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["abc"], mode: "cut" };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));

    await sendText(user, "Will it break?");

    expect(await screen.findByRole("alert")).toHaveTextContent(/Something went wrong while answering/);
    expect((screen.getByLabelText(/^message$/i) as HTMLTextAreaElement).value).toBe("");
    expect(screen.getByLabelText(/user message/i)).toHaveTextContent("Will it break?");
    const bubble = screen.getByLabelText(/assistant message/i);
    expect(bubble).toHaveTextContent("abc");
    expect(bubble).toHaveAttribute("data-status", "error");
  });

  it("LUM-1188: a model error shows once as a failed answer with Retry, is announced as itself, and asks for no follow-ups", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    const sentence = "The model could not answer.";
    core.answer = { chunks: [], modelError: sentence };
    const { client, fetchImpl } = buildClientWithSpy({ core });
    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));
    const announced: string[] = [];
    const announcer = screen.getByTestId("chat-announcer");
    const obs = new MutationObserver(() => announced.push(announcer.textContent ?? ""));
    obs.observe(announcer, { childList: true, characterData: true, subtree: true });

    await sendText(user, "Will it answer?");

    await waitFor(() => expect(announcer).toHaveTextContent(sentence));
    const bubble = screen.getByLabelText(/assistant message/i);
    expect(bubble).toHaveAttribute("data-status", "error");
    expect(within(bubble).getAllByText(sentence)).toHaveLength(1);
    // Retry waits for the refetch after the stream.
    expect(await within(bubble).findByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(announced.join(" ")).not.toContain("Lumogis answered");
    expect(fetchImpl.mock.calls.some(([u]) => String(u).endsWith("/chat/followups"))).toBe(false);
    obs.disconnect();
  });

  it("LUM-1188: a model error after some answer text keeps the text in a failed answer", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["Half an answer."], modelError: " The model could not answer." };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));

    await sendText(user, "Will it finish?");

    await waitFor(() => expect(screen.getByLabelText(/assistant message/i)).toHaveAttribute("data-status", "error"));
    await waitFor(() => expect(screen.queryByRole("button", { name: /stop/i })).not.toBeInTheDocument());
    expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent(
      "Half an answer. The model could not answer.",
    );
  });

  it("LUM-1188: Stop after a model error has arrived wins: the answer is stopped, not failed", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    const sentence = "The model could not answer.";
    core.answer = { chunks: [], modelError: sentence, mode: "hold" };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Will it answer?");
    await waitFor(() => expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent(sentence));

    await user.click(await screen.findByRole("button", { name: /stop/i }));

    await waitFor(() => expect(screen.getByTestId("chat-announcer")).toHaveTextContent("Answer stopped"));
    expect(screen.getByLabelText(/assistant message/i)).toHaveAttribute("data-status", "stopped");
  });

  it("LUM-1188: a blank piece after a tool round and no text is an empty answer, not an answer", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["\n\n"], steps: [{ kind: "tool", label: "Searched your files", ran: true }] };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    const announced: string[] = [];
    const announcer = screen.getByTestId("chat-announcer");
    const obs = new MutationObserver(() => announced.push(announcer.textContent ?? ""));
    obs.observe(announcer, { childList: true, characterData: true, subtree: true });

    await sendText(user, "Look it up");

    await waitFor(() => expect(announcer).toHaveTextContent(EMPTY_ANSWER_COPY));
    expect(announced.join(" ")).not.toContain("Lumogis answered");
    obs.disconnect();
  });

  it("a request that fails before Core's first chunk keeps the question as Not sent, with Retry; the composer stays empty", async () => {
    const user = userEvent.setup();
    renderChat(
      buildClient({
        chat: () => {
          throw new TypeError("Failed to fetch");
        },
      }),
    );
    await waitFor(() => screen.getByLabelText(/model$/i));

    await sendText(user, "Lost in the network");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Check your connection");
    expect(alert).not.toHaveTextContent("Failed to fetch");
    expect((screen.getByLabelText(/^message$/i) as HTMLTextAreaElement).value).toBe("");
    expect(screen.getByLabelText(/user message/i)).toHaveTextContent("Lost in the network");
    expect(screen.getByText("Not sent")).toBeInTheDocument();
  });
});

describe("ChatPage — saved chats (LUM-994): how a saved chat reads", () => {
  it("shows the messages in seq order, hides system rows, and keeps a seed as a message", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(3, "user", "third"),
        savedMessage(1, "user", "first"),
        savedMessage(4, "system", "HIDDEN-SYSTEM-NOTE"),
        savedMessage(2, "assistant", "second"),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("third");
    const log = screen.getByRole("region", { name: /conversation transcript/i });
    const order = within(log)
      .getAllByRole("article")
      .map((a) => a.textContent ?? "");
    expect(order[0]).toContain("first");
    expect(order[1]).toContain("second");
    expect(order[2]).toContain("third");
    expect(order).toHaveLength(3);
    expect(screen.queryByText("HIDDEN-SYSTEM-NOTE")).not.toBeInTheDocument();
  });

  it("renders each saved answer by its status: complete + sources, stopped, stopped with no text, error", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "Q1"),
        savedMessage(2, "assistant", "Complete answer", {
          source_refs: [
            { chunk_index: 0, file_path: "/workspace/uploads/u/793df19f88a64bba9137da1f189206c5_boiler-invoice.pdf", score: 0.9, score_kind: "bi_encoder" },
            { chunk_index: 1, file_path: "/workspace/uploads/u/793df19f88a64bba9137da1f189206c5_boiler-invoice.pdf", score: 0.8, score_kind: "bi_encoder" },
          ],
        }),
        savedMessage(3, "user", "Q2"),
        savedMessage(4, "assistant", "Half an answer", { status: "stopped" }),
        savedMessage(5, "user", "Q3"),
        savedMessage(6, "assistant", "", { status: "stopped" }),
        savedMessage(7, "user", "Q4"),
        savedMessage(8, "assistant", "It broke.\n\nThe model is unavailable right now.", { status: "error" }),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Complete answer");

    const answers = screen.getAllByLabelText(/assistant message/i);
    expect(answers).toHaveLength(4);
    // complete: the Sources line, from the saved references.
    expect(within(answers[0]!).getByTestId("chat-sources")).toHaveTextContent("boiler-invoice.pdf");
    expect(within(answers[0]!).queryByText("Stopped")).toBeNull();
    // stopped: its text, then one "Stopped" line.
    expect(answers[1]).toHaveAttribute("data-status", "stopped");
    expect(answers[1]).toHaveTextContent("Half an answer");
    expect(within(answers[1]!).getAllByText("Stopped")).toHaveLength(1);
    // stopped with no text: just "Stopped", no empty text block.
    expect(answers[2]).toHaveAttribute("data-status", "stopped");
    expect(within(answers[2]!).getByText("Stopped")).toBeInTheDocument();
    expect(answers[2]!.querySelectorAll("div.text-sm").length).toBe(0);
    // error: its text (it ends with the error line the user saw), in the error style.
    expect(answers[3]).toHaveAttribute("data-status", "error");
    expect(answers[3]).toHaveTextContent("The model is unavailable right now.");
    expect(answers[3]!.querySelector(".text-destructive")).not.toBeNull();
  });

  it("another device is mid-answer: shows the typing indicator, and the answer once it settles", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [savedMessage(1, "user", "Q1"), savedMessage(2, "assistant", "", { status: "streaming" })],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    expect(await screen.findByTestId("chat-typing-indicator")).toBeInTheDocument();

    core.finalize(CHAT_ID, "complete", "Done elsewhere");
    await waitFor(() => expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent("Done elsewhere"), {
      timeout: 4000,
    });
    expect(screen.queryByTestId("chat-typing-indicator")).toBeNull();
  });

  it("an existing chat cannot be sent to until its messages are loaded", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Q"), savedMessage(2, "assistant", "A")] });
    core.detailMode = "hang";
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByLabelText(/^message$/i);
    await user.type(screen.getByLabelText(/^message$/i), "Too early");
    expect(screen.getByRole("button", { name: /send/i })).toBeDisabled();
    expect(core.chatBodies).toHaveLength(0);
  });

  it("an existing chat that failed to load offers Try again and cannot be sent to", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Q"), savedMessage(2, "assistant", "A")] });
    core.detailMode = { status: 500 };
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    expect(await screen.findByText(/Could not open this chat/)).toBeInTheDocument();
    await user.type(screen.getByLabelText(/^message$/i), "Too early");
    expect(screen.getByRole("button", { name: /send/i })).toBeDisabled();

    core.detailMode = "ok";
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("A")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: /send/i })).toBeEnabled());
  });

  it("a saved chat opens on the model it last used when that model is on", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { model: "ollama-mistral", messages: [savedMessage(1, "user", "Q"), savedMessage(2, "assistant", "A")] });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("A");
    await waitFor(async () => expect(((await screen.findByLabelText(/model$/i)) as HTMLSelectElement).value).toBe("ollama-mistral"));
  });
});

describe("ChatPage — saved chats (LUM-994): which chat is open", () => {
  const withChat = (): FakeChatCore => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { title: "Roof", messages: [savedMessage(1, "user", "Roof Q"), savedMessage(2, "assistant", "Roof A")] });
    return core;
  };

  it("opening /chat/<id> remembers it, and /chat then reopens it", async () => {
    const core = withChat();
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Roof A");
    expect(getLastOpenConversationId()).toBe(CHAT_ID);
  });

  it("/chat with no navigation hint redirects to the last open chat", async () => {
    setLastOpenConversationId(CHAT_ID);
    renderChat(buildClient({ core: withChat() }));
    await waitFor(() => expect(here()).toBe(`/chat/${CHAT_ID}`));
    expect(await screen.findByText("Roof A")).toBeInTheDocument();
  });

  it("/chat with state.newChat stays a new chat", async () => {
    setLastOpenConversationId(CHAT_ID);
    renderChat(buildClient({ core: withChat() }), undefined, { state: { newChat: true } });
    await screen.findByTestId("chat-home");
    expect(here()).toBe("/chat");
    expect(screen.queryByText("Roof A")).not.toBeInTheDocument();
  });

  it("/chat with a prefill stays a new chat, fills the composer, and keeps staying a new chat", async () => {
    setLastOpenConversationId(CHAT_ID);
    renderChat(buildClient({ core: withChat() }), undefined, { state: { prefill: "What do I know about Anna?" } });
    await waitFor(() =>
      expect((screen.getByLabelText(/^message$/i) as HTMLTextAreaElement).value).toBe("What do I know about Anna?"),
    );
    // The prefill is consumed, but an empty state must not send us back to the last open chat.
    await waitFor(() => expect(hereState()).toEqual({ newChat: true }));
    expect(here()).toBe("/chat");
  });

  it("/chat with no last open chat is a new chat", async () => {
    renderChat(buildClient({ core: withChat() }));
    await screen.findByTestId("chat-home");
    expect(here()).toBe("/chat");
  });

  it("an old /chat?session=<id> link opens that chat (LUM-414)", async () => {
    renderChat(buildClient({ core: withChat() }), undefined, { path: `/chat?session=${CHAT_ID}` });
    await waitFor(() => expect(here()).toBe(`/chat/${CHAT_ID}`));
    expect(await screen.findByText("Roof A")).toBeInTheDocument();
  });

  it("New chat goes to /chat as a new chat and asks Core for the summary of the chat it leaves", async () => {
    const user = userEvent.setup();
    const core = withChat();
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Roof A");

    await user.click(screen.getByRole("button", { name: /^New chat$/i }));

    await waitFor(() => expect(core.summarised).toEqual([CHAT_ID]));
    expect(here()).toBe("/chat");
    expect(hereState()).toEqual({ newChat: true });
    await screen.findByTestId("chat-home");
  });

  it("New chat on a chat with no messages does not ask for a summary", async () => {
    const user = userEvent.setup();
    const core = withChat();
    renderChat(buildClient({ core }));
    await screen.findByTestId("chat-home");

    await user.click(screen.getByRole("button", { name: /^New chat$/i }));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    expect(core.summarised).toEqual([]);
  });

  it("leaving a chat that holds no messages (only a summary) does not ask for another summary", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { title: "Summary only", summary: "Quote for the garage roof." });
    core.continueSeed = [{ role: "user", content: "[Prior conversation context] Quote." }];
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText(/Prior conversation context/);

    await user.click(screen.getByRole("button", { name: /^New chat$/i }));
    await screen.findByTestId("chat-home");

    expect(core.summarised).toEqual([]);
  });

  it("choosing another chat in the list opens it and asks for the summary of the one it leaves", async () => {
    const user = userEvent.setup();
    const core = withChat();
    core.addChat(OTHER_ID, { title: "Garden", messages: [savedMessage(1, "user", "Garden Q"), savedMessage(2, "assistant", "Garden A")] });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Roof A");

    await user.click(await screen.findByRole("button", { name: /^Garden/ }));

    await waitFor(() => expect(here()).toBe(`/chat/${OTHER_ID}`));
    expect(await screen.findByText("Garden A")).toBeInTheDocument();
    expect(screen.queryByText("Roof A")).not.toBeInTheDocument();
    expect(core.summarised).toEqual([CHAT_ID]);
    expect(getLastOpenConversationId()).toBe(OTHER_ID);
  });

  it("deleting the open chat from the list goes to /chat and forgets it", async () => {
    const user = userEvent.setup();
    const core = withChat();
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Roof A");

    await user.click(await screen.findByRole("button", { name: "Actions for Roof" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete chat" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete chat" }));

    await waitFor(() => expect(here()).toBe("/chat"));
    expect(getLastOpenConversationId()).toBeNull();
    await screen.findByTestId("chat-home");
    expect(screen.queryByText("Roof A")).not.toBeInTheDocument();
    expect(core.deleted.has(CHAT_ID)).toBe(true);
  });

  it("on a touch screen the row's Chat options sheet deletes the open chat the same way", async () => {
    const user = userEvent.setup();
    const core = withChat();
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Roof A");

    // The top bar's menu keeps its own name; the row's button names its chat.
    expect(screen.getByRole("button", { name: "Chat options" })).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Chat options for Roof" }));
    const sheet = await screen.findByRole("dialog", { name: "Roof" });
    await user.click(within(sheet).getByRole("button", { name: "Delete chat" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete chat" }));

    await waitFor(() => expect(here()).toBe("/chat"));
    expect(getLastOpenConversationId()).toBeNull();
    expect(core.deleted.has(CHAT_ID)).toBe(true);
  });
});

describe("ChatPage — saved chats (LUM-994): old tabs, summary-only and shared chats", () => {
  it("uploads the threads an old build left in this tab once, removes the key, and reads the list again", async () => {
    sessionStorage.setItem(
      "lumogis-chat-threads",
      JSON.stringify({
        v: 1,
        state: {
          activeId: null,
          threads: [
            {
              id: CHAT_ID,
              title: "Old tab chat",
              model: "llama",
              createdAt: 1,
              updatedAt: 2,
              messages: [
                { id: "u_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1", role: "user", content: "Old question", createdAt: 1 },
                { id: "a_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2", role: "assistant", content: "Old answer", createdAt: 2, status: "complete" },
              ],
            },
          ],
        },
      }),
    );
    const core = new FakeChatCore();
    renderChat(buildClient({ core }));

    await waitFor(() => expect(sessionStorage.getItem("lumogis-chat-threads")).toBeNull());
    expect(core.legacy.map((r) => r.method)).toEqual(["PUT", "POST", "POST"]);
    expect(core.legacy.map((r) => r.body.content ?? r.body.title)).toEqual(["Old tab chat", "Old question", "Old answer"]);
    await waitFor(() => expect(core.listGets).toBeGreaterThanOrEqual(2));
  });

  it("a chat that has only a summary continues in place: its seed is the start of the saved chat", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { title: "Old summarised chat", summary: "Quote for the garage roof." });
    core.continueSeed = [
      { role: "user", content: "[Prior conversation context] Quote for the garage roof." },
      { role: "assistant", content: "Understood. What would you like to know?" },
    ];
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    expect(await screen.findByText(/Prior conversation context/)).toBeInTheDocument();
    expect(core.continues).toEqual([CHAT_ID]);
    // Send waits for the seed: it must be in the first turn.
    await waitFor(() => expect(screen.getByLabelText(/^message$/i)).toBeEnabled());

    await sendText(user, "What was the second quote?");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));

    const body = core.chatBodies[0]!;
    expect(body.conversation_id).toBe(CHAT_ID);
    expect(body.after_message_id).toBeNull();
    expect((body.messages as Array<{ content: string }>).map((m) => m.content)).toEqual([
      "[Prior conversation context] Quote for the garage roof.",
      "Understood. What would you like to know?",
      "What was the second quote?",
    ]);
    await waitFor(() => expect(screen.getAllByLabelText(/assistant message/i).at(-1)).toHaveTextContent("ok"));
    // The seed is not shown twice once the turn is in.
    expect(screen.getAllByText(/Prior conversation context/)).toHaveLength(1);
  });

  it("a household-shared chat is read-only: its summary, no composer, and 'Continue in a new chat' carries the seed into a new one", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { title: "Anna's roof chat", summary: "Anna got two quotes.", isOwner: false, readOnly: true });
    core.continueSeed = [
      { role: "user", content: "[Prior conversation context] Anna got two quotes." },
      { role: "assistant", content: "Understood." },
    ];
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });

    const summary = await screen.findByTestId("shared-chat-summary");
    expect(summary).toHaveTextContent("Anna got two quotes.");
    expect(screen.queryByLabelText(/^message$/i)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Continue in a new chat" }));

    await waitFor(() => expect(here()).toBe("/chat"));
    expect(core.continues).toEqual([CHAT_ID]);
    await sendText(user, "Which quote was cheaper?");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    const body = core.chatBodies[0]!;
    expect(body.conversation_id).not.toBe(CHAT_ID);
    expect(body.after_message_id).toBeNull();
    expect((body.messages as Array<{ content: string }>).map((m) => m.content)).toEqual([
      "[Prior conversation context] Anna got two quotes.",
      "Understood.",
      "Which quote was cheaper?",
    ]);
  });
});


describe("ChatPage — model picker leaves off models out; the privacy hint still explains (LUM-881, LUM-1047 fix pass 2)", () => {
  const catalog = (claude: Record<string, unknown>) => () =>
    jsonResponse(200, {
      models: [
        { id: "ollama-mistral", label: "Ollama (mistral)", is_local: true, enabled: true, provider: "ollama" },
        { id: "claude", label: "Claude", is_local: false, enabled: false, provider: "anthropic", ...claude },
      ],
    });
  /** Positive control first: the list loaded and the usable model is offered. */
  const expectClaudeLeftOut = async () => {
    expect(await screen.findByRole("option", { name: "Ollama (mistral)" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: /^Claude/ })).toBeNull();
  };

  it("(a) privacy_mode: not offered, and the hint under the box says why", async () => {
    renderChat(buildClient({ models: catalog({ disabled_reason: "privacy_mode" }) }));
    await expectClaudeLeftOut();
    expect(await screen.findByTestId("privacy-blocked-hint")).toBeInTheDocument();
  });

  it("(b) no_credentials: not offered, no hint", async () => {
    renderChat(buildClient({ models: catalog({ disabled_reason: "no_credentials" }) }));
    await expectClaudeLeftOut();
    expect(screen.queryByTestId("privacy-blocked-hint")).not.toBeInTheDocument();
  });

  it("(c) optional_disabled: not offered, no hint", async () => {
    renderChat(buildClient({ models: catalog({ disabled_reason: "optional_disabled" }) }));
    await expectClaudeLeftOut();
    expect(screen.queryByTestId("privacy-blocked-hint")).not.toBeInTheDocument();
  });

  it("(d) old server without the field: not offered, no hint", async () => {
    renderChat(buildClient({ models: catalog({}) }));
    await expectClaudeLeftOut();
    expect(screen.queryByTestId("privacy-blocked-hint")).not.toBeInTheDocument();
  });

  it("(e) an unknown future reason: not offered, no hint", async () => {
    renderChat(buildClient({ models: catalog({ disabled_reason: "breaker_open" }) }));
    await expectClaudeLeftOut();
    expect(screen.queryByTestId("privacy-blocked-hint")).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// LUM-853 — chat empty-library state
// ---------------------------------------------------------------------------

// LUM-1047 fix pass (E2): a one-line note replaces the card and its heading.
const EMPTY_NOTE = "No documents yet.";

function wowReadyResponse(): Response {
  return jsonResponse(200, {
    entities_ready: true,
    top_entities: [],
    wow_dismissed_at: null,
    onboarding_completed_at: "2026-01-01T00:00:00Z",
  });
}

interface StubbedStreams {
  spy: MockInstance;
  controllers: ReadableStreamDefaultController<Uint8Array>[];
}

/** `/api/v1/events` -> a never-closing event stream; every other global fetch rejects. */
function stubEventStreams(): StubbedStreams {
  const controllers: ReadableStreamDefaultController<Uint8Array>[] = [];
  const spy = vi.spyOn(globalThis, "fetch").mockImplementation((async (
    input: RequestInfo | URL,
    init?: RequestInit,
  ) => {
    const path = new URL(String(input), "http://x").pathname;
    if (path !== "/api/v1/events") throw new TypeError(`unexpected global fetch: ${path}`);
    let ctl!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        ctl = c;
      },
    });
    controllers.push(ctl);
    init?.signal?.addEventListener("abort", () => {
      try {
        ctl.close();
      } catch {
        /* already closed */
      }
    });
    return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  }) as typeof fetch);
  return { spy, controllers };
}

/** Streams to /api/v1/events that have not been aborted. */
function openEventStreams(spy: MockInstance): number {
  return spy.mock.calls.filter((c) => {
    const path = new URL(String(c[0]), "http://x").pathname;
    return path === "/api/v1/events" && (c[1] as RequestInit | undefined)?.signal?.aborted === false;
  }).length;
}

function documentsCalls(fetchImpl: MockInstance): number {
  return fetchImpl.mock.calls.filter(
    (c) => new URL(String(c[0]), "http://x").pathname === "/api/v1/documents",
  ).length;
}

describe("ChatPage — first chat starts on a usable model (LUM-310)", () => {
  const llama = { id: "llama", label: "llama", is_local: true, enabled: true, provider: "ollama" };
  const claudeNoKey = {
    id: "claude",
    label: "Claude",
    is_local: false,
    enabled: false,
    provider: "anthropic",
    disabled_reason: "no_credentials",
  };
  const picker = async () => (await screen.findByLabelText(/model$/i)) as HTMLSelectElement;

  it("a catalog that failed during boot and then loads moves the chat off the hard-coded default", async () => {
    // A fresh install: Lumogis Web opens before the orchestrator answers, so the
    // first /api/v1/models fails and the seed thread gets DEFAULT_MODEL ("claude").
    // Claude is in the catalog (no key) once it loads, but it cannot be used.
    const user = userEvent.setup();
    let calls = 0;
    const client = buildClient({
      models: () =>
        ++calls === 1
          ? jsonResponse(503, { detail: "models_unavailable" })
          : jsonResponse(200, { models: [llama, claudeNoKey] }),
    });
    renderChat(client);
    await user.click(await screen.findByRole("button", { name: /retry/i }));
    await waitFor(async () => expect((await picker()).value).toBe("llama"));
  });

  it("a disabled model listed first is never the starting model", async () => {
    renderChat(buildClient({ models: () => jsonResponse(200, { models: [claudeNoKey, llama] }) }));
    await waitFor(async () => expect((await picker()).value).toBe("llama"));
  });

  it("a saved chat on a model that is now off moves to a usable one", async () => {
    // The chat last used "claude"; it has no key now, and the local model is ready.
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { model: "claude", messages: [savedMessage(1, "user", "Q"), savedMessage(2, "assistant", "A")] });
    renderChat(
      buildClient({ core, models: () => jsonResponse(200, { models: [llama, claudeNoKey] }) }),
      undefined,
      { path: `/chat/${CHAT_ID}` },
    );
    await screen.findByText("A");
    await waitFor(async () => expect((await picker()).value).toBe("llama"));
  });

  it("a saved chat on a missing model goes to a local one, not to an online default", async () => {
    const claude = { ...claudeNoKey, enabled: true, disabled_reason: null };
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { model: "gone", messages: [savedMessage(1, "user", "Q"), savedMessage(2, "assistant", "A")] });
    renderChat(
      buildClient({ core, models: () => jsonResponse(200, { models: [claude, llama], default_model_id: "claude" }) }),
      undefined,
      { path: `/chat/${CHAT_ID}` },
    );
    await screen.findByText("A");
    await waitFor(async () => expect((await picker()).value).toBe("llama"));
  });

  it("with no usable model it keeps the current one rather than guessing", async () => {
    // LUM-1047 fix pass 2: with nothing usable the chip is a link to Settings → AI models; the
    // kept model is no longer visible here (pickStartModel's own tests cover the choice).
    renderChat(buildClient({ models: () => jsonResponse(200, { models: [claudeNoKey] }) }));
    const link = await screen.findByRole("link", { name: /No model available/ });
    expect(link).toHaveAttribute("href", "/settings/models");
    expect(screen.queryByRole("combobox", { name: "Model" })).toBeNull();
  });
});

describe("ChatPage — empty library (LUM-853)", () => {
  let streams: StubbedStreams;
  beforeEach(() => {
    streams = stubEventStreams();
  });

  it("1 offers source setup when the thread and the library are both empty", async () => {
    const { client } = buildClientWithSpy({
      documents: () => documentsResponse([]),
      wow: wowReadyResponse,
    });
    renderChat(client);
    await screen.findByText(EMPTY_NOTE);
    const note = screen.getByTestId("chat-library-note");
    expect(within(note).getByRole("link", { name: "Add a feed" })).toHaveAttribute("href", "/settings/feeds");
    expect(within(note).getByRole("link", { name: "Upload a file" })).toHaveAttribute("href", "/documents");
    expect(screen.queryByRole("heading", { name: /No documents/ })).toBeNull();

    const log = screen.getByRole("region", { name: /conversation transcript/i });
    expect(log.contains(note)).toBe(false);
    // After the transcript in document order.
    expect(log.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // LUM-993: one history line (not the three old "ephemeral" sentences), outside the transcript.
    const line = screen.getAllByText(help.chat.history);
    expect(line).toHaveLength(1);
    expect(log.contains(line[0]!)).toBe(false);
    expect(screen.queryByText(/ephemeral/i)).toBeNull();

    // LUM-1009 D15: the starter chips show too (general ones: there are no documents),
    // chips first, then the library note; only the documents stream is open.
    await waitFor(() => expect(openEventStreams(streams.spy)).toBe(1));
    const gate = await screen.findByTestId("wow-gate");
    expect(within(gate).getByRole("button", { name: "Plan five easy dinners for this week." })).toBeInTheDocument();
    expect(gate.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("2 keeps today's chat when the library has documents", async () => {
    renderChat(buildClient({ documents: () => documentsResponse([oneDoc]), wow: wowReadyResponse }));
    await screen.findByRole("combobox", { name: "Model" });
    await screen.findByTestId("wow-gate");
    expect(screen.queryByText(EMPTY_NOTE)).toBeNull();
    expect(screen.queryByRole("link", { name: "Add a feed" })).toBeNull();
    expect(screen.getByText(help.chat.history)).toBeInTheDocument();
  });

  it("3 shows nothing new while the documents list is loading", async () => {
    renderChat(buildClient({ documents: () => new Promise<Response>(() => undefined) }));
    await screen.findByRole("combobox", { name: "Model" });
    expect(screen.queryByText(EMPTY_NOTE)).toBeNull();
    expect(screen.getByText(help.chat.history)).toBeInTheDocument();
  });

  it("4 shows nothing new when the documents list fails", async () => {
    const { client, fetchImpl } = buildClientWithSpy({ documents: () => jsonResponse(500, { detail: "boom" }) });
    renderChat(client);
    await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(documentsCalls(fetchImpl)).toBeGreaterThan(0));
    expect(screen.queryByText(EMPTY_NOTE)).toBeNull();
    expect(screen.queryByRole("link", { name: "Add a feed" })).toBeNull();
  });

  it("5 flips to normal chat when a document lands (SSE path)", async () => {
    let calls = 0;
    const { client, fetchImpl } = buildClientWithSpy({
      documents: () => {
        calls += 1;
        return documentsResponse(calls === 1 ? [] : [oneDoc]);
      },
      wow: wowReadyResponse,
    });
    renderChat(client);
    await screen.findByText(EMPTY_NOTE);
    await waitFor(() => expect(openEventStreams(streams.spy)).toBe(1));
    expect(documentsCalls(fetchImpl)).toBe(1);

    const enc = new TextEncoder();
    await act(async () => {
      for (const c of streams.controllers) {
        try {
          c.enqueue(enc.encode("event: document_status_changed\ndata: {}\n\n"));
        } catch {
          /* aborted stream */
        }
      }
    });
    await waitFor(() => expect(screen.queryByText(EMPTY_NOTE)).toBeNull());
    expect(documentsCalls(fetchImpl)).toBe(2);
  });

  it("6 does not show the empty-library state on a non-empty thread", async () => {
    const user = userEvent.setup();
    renderChat(buildClient({ documents: () => documentsResponse([]), wow: wowReadyResponse }));
    await screen.findByText(EMPTY_NOTE);
    await user.type(screen.getByLabelText(/^message$/i), "Hi");
    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getAllByLabelText(/assistant message/i)[0]).toHaveTextContent("ok"));
    expect(screen.queryByText(EMPTY_NOTE)).toBeNull();
  });

  it("7 copy names documents and avoids member-facing scope words", async () => {
    renderChat(buildClient({ documents: () => documentsResponse([]), wow: wowReadyResponse }));
    await screen.findByText(EMPTY_NOTE);
    const text = screen.getByTestId("chat-library-note").textContent ?? "";
    expect(text).toMatch(/documents/i);
    expect(text).not.toMatch(/\b(personal|shared|system)\b/i);
    // Never claim the account (or Lumogis) is empty: it names the missing category only.
    expect(text).not.toMatch(/account is empty|nothing here|lumogis is empty|no data/i);
  });

  it("8 an in-flight upload counts as a document", async () => {
    renderChat(
      buildClient({
        documents: () => documentsResponse([{ ...oneDoc, status: "indexing", in_flight_job_id: 7 }]),
      }),
    );
    await screen.findByRole("combobox", { name: "Model" });
    expect(screen.queryByText(EMPTY_NOTE)).toBeNull();
  });

  it("9 does not open the documents stream on a populated library", async () => {
    renderChat(buildClient({ documents: () => documentsResponse([oneDoc]), wow: wowReadyResponse }));
    await screen.findByTestId("wow-gate");
    expect(openEventStreams(streams.spy)).toBe(0);
  });

  it("14 a signed-in member with an empty library reaches chat and is offered sources", async () => {
    seedSignedInDevice("u1");
    const { client } = buildClientWithSpy({
      documents: () => documentsResponse([]),
      wow: () =>
        jsonResponse(200, {
          entities_ready: false,
          top_entities: [],
          wow_dismissed_at: null,
          onboarding_completed_at: "2026-01-01T00:00:00Z",
        }),
    });
    renderChat(client);
    await screen.findByText(EMPTY_NOTE);
    expect(screen.getByRole("link", { name: "Add a feed" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Sign in" })).toBeNull();
  });
});

// ── LUM-1015: chat basics ────────────────────────────────────────────────────

function twoTurnChat(core: FakeChatCore): void {
  core.addChat(CHAT_ID, {
    messages: [
      savedMessage(1, "user", "First question"),
      savedMessage(2, "assistant", "First answer"),
      savedMessage(3, "user", "Second question"),
      savedMessage(4, "assistant", "Second answer"),
    ],
  });
}

describe("ChatPage — controls (LUM-1015)", () => {
  it("Regenerate sends one replace of the last question, hides the old answer, and keeps the rows before it (Web 18)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    twoTurnChat(core);
    core.answer = { chunks: ["A better answer"] };
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Second answer");

    await user.click(screen.getAllByRole("button", { name: "Regenerate" })[0]!);

    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    const body = core.chatBodies[0]!;
    expect(body.replaces_message_id).toBe(savedMessage(3, "user", "").message_id);
    expect(body.after_message_id).toBe(savedMessage(4, "assistant", "").message_id);
    expect((body.messages as Array<{ content: string }>).map((m) => m.content)).toEqual([
      "First question",
      "First answer",
      "Second question",
    ]);
    expect(await screen.findByText("A better answer")).toBeInTheDocument();
    expect(screen.queryByText("Second answer")).not.toBeInTheDocument();
    expect(screen.getByText("First answer")).toBeInTheDocument();
    expect(screen.getAllByLabelText(/user message/i)).toHaveLength(2); // no duplicate question
    expect(core.replaced).toEqual([savedMessage(3, "user", "").message_id]);
  });

  it("Edit opens a box with the text; Esc cancels without a request; Send replaces that question (Web 19)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    twoTurnChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Second answer");

    await user.click(screen.getAllByRole("button", { name: "Edit" })[0]!); // First question
    const box = screen.getByDisplayValue("First question");
    // LUM-1014: an edit adds a version; nothing after it is replaced.
    expect(screen.getByText(/Your earlier version is kept/)).toBeInTheDocument();
    expect(screen.queryByText(/Replies after this message will be replaced/)).not.toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByDisplayValue("First question")).not.toBeInTheDocument();
    expect(core.chatBodies).toHaveLength(0);

    await user.click(screen.getAllByRole("button", { name: "Edit" })[0]!);
    const edit = screen.getByDisplayValue("First question");
    await user.clear(edit);
    expect(within(edit.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" })).toBeDisabled();
    await user.type(edit, "First, reworded");
    await user.click(within(edit.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.replaces_message_id).toBe(savedMessage(1, "user", "").message_id);
    expect((core.chatBodies[0]!.messages as Array<{ content: string }>).at(-1)!.content).toBe("First, reworded");
    expect(box).toBeDefined();
    // The stubbed core still truncates on replace; the real one keeps both versions (pytest).
    await waitFor(() => expect(screen.queryByText("Second answer")).not.toBeInTheDocument());
  });

  it("Edit of the last question also says the earlier version is kept (LUM-1014)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    twoTurnChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Second answer");
    await user.click(screen.getAllByRole("button", { name: "Edit" })[1]!);
    expect(screen.queryByText(/Replies after this message will be replaced/)).not.toBeInTheDocument();
    expect(screen.getByText(/Your earlier version is kept/)).toBeInTheDocument();
  });

  it("an answer that hit its length limit shows Cut off, Continue and Retry; Continue sends a plain 'Continue' turn (Web 22)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["part of an ans"], finish: "length" };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Tell me a lot");

    expect(await screen.findByTestId("cut-off-badge")).toHaveTextContent("Cut off");
    // Continue and Retry need the chat's address; the fake core sends the whole stream at once, so the
    // route update can land one render after the badge. Wait for them instead of reading synchronously.
    expect(await screen.findByRole("button", { name: "Continue" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();

    core.answer = { chunks: [" ...and the rest"] };
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    const second = core.chatBodies[1]!;
    expect(second.replaces_message_id).toBeUndefined();
    const wire = second.messages as Array<{ role: string; content: string }>;
    expect(wire.at(-1)).toEqual({ role: "user", content: "Continue" });
    expect(wire.at(-2)).toEqual({ role: "assistant", content: "part of an ans" }); // the cut-off answer is sent back
  });

  it("a saved stopped row with cut_off set shows Stopped, never Cut off (Web 47)", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "q"),
        savedMessage(2, "assistant", "partial", { status: "stopped", cut_off: true }),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("partial");
    expect(screen.queryByTestId("cut-off-badge")).not.toBeInTheDocument();
    expect(screen.getByText("Stopped")).toBeInTheDocument();
  });

  it("Retry of an unsent question resends the SAME user_message_id; when the refetch holds it, no request is made (Web 20)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    let fail = true;
    const setDraftSpy = vi.spyOn(drafts, "setDraft");
    const client = buildClient({
      core,
      chat: (init) => {
        if (fail) return jsonResponse(503, { detail: { error: "conversation_store_unavailable" } });
        return core.handle(new URL("/api/v1/chat/completions", "http://x"), init) as Response;
      },
    });
    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Save me");
    await screen.findByText("Not sent");
    expect(setDraftSpy.mock.calls.some(([, text]) => text === "Save me")).toBe(true);

    fail = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(screen.getAllByLabelText(/user message/i)).toHaveLength(1); // one question bubble, not two
  });

  it("a replace answered 503 leaves the old answer visible and the error shown; Edit reopens the box (Web 38)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    twoTurnChat(core);
    renderChat(
      buildClient({ core, chat: () => jsonResponse(503, { detail: { error: "conversation_store_unavailable" } }) }),
      undefined,
      { path: `/chat/${CHAT_ID}` },
    );
    await screen.findByText("Second answer");
    await user.click(screen.getAllByRole("button", { name: "Edit" })[1]!);
    const edit = screen.getByDisplayValue("Second question");
    await user.clear(edit);
    await user.type(edit, "Second, reworded");
    await user.click(within(edit.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Lumogis could not save this chat right now");
    expect(screen.getByText("Second answer")).toBeInTheDocument();
    expect(screen.queryByText("Not sent")).not.toBeInTheDocument();
    expect(await screen.findByDisplayValue("Second, reworded")).toBeInTheDocument();
  });

  it("a replace answered 500 after Core committed the delete refetches instead of reopening the edit box (VERIFY-PLAN)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    twoTurnChat(core);
    const setDraftSpy = vi.spyOn(drafts, "setDraft");
    renderChat(
      buildClient({
        core,
        chat: () => {
          // Core deleted the target, then failed before answering.
          core.chats.get(CHAT_ID)!.messages.splice(2);
          return jsonResponse(500, { detail: "internal_error" });
        },
      }),
      undefined,
      { path: `/chat/${CHAT_ID}` },
    );
    await screen.findByText("Second answer");
    await user.click(screen.getAllByRole("button", { name: "Edit" })[1]!);
    const edit = screen.getByDisplayValue("Second question");
    await user.clear(edit);
    await user.type(edit, "Second, reworded");
    await user.click(within(edit.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));

    await screen.findByRole("alert");
    await waitFor(() => expect(screen.queryByText("Second answer")).not.toBeInTheDocument());
    // The edit box does not reopen on a row Core already deleted; the words go to the draft.
    expect(document.querySelector('[data-slot="edit-question"]')).toBeNull();
    expect(setDraftSpy.mock.calls.some(([, text]) => text === "Second, reworded")).toBe(true);
  });

  it("a replace whose target is gone sends nothing and shows the message_not_found copy (Web 37)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    twoTurnChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Second answer");
    await user.click(screen.getAllByRole("button", { name: "Edit" })[1]!);
    const edit = screen.getByDisplayValue("Second question");
    // Another device removed the question before this tab refetched.
    core.chats.get(CHAT_ID)!.messages.splice(2);
    await user.type(edit, "!");
    await user.click(within(edit.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no longer in this chat");
    expect(core.chatBodies).toHaveLength(0);
  });

  it("409 answer_in_progress on a replace: waits 1 s, refetches, sends once more; a second 409 shows the copy (Web 39)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    twoTurnChat(core);
    core.refuseReplace = "answer_in_progress";
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Second answer");
    await user.click(screen.getAllByRole("button", { name: "Regenerate" })[0]!);
    await waitFor(() => expect(core.chatBodies).toHaveLength(2), { timeout: 4000 });
    expect(core.chatBodies[1]!.replaces_message_id).toBe(core.chatBodies[0]!.replaces_message_id);
    expect(core.replaced).toHaveLength(1);
  });

  it("the composer can be typed into while an answer streams, but does not send (Web 28)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["partial"], mode: "hold" };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Go");
    await screen.findByRole("button", { name: "Stop" });
    const box = screen.getByLabelText(/^message$/i) as HTMLTextAreaElement;
    expect(box).toBeEnabled();
    await user.type(box, "next question{Enter}");
    expect(box.value).toBe("next question");
    expect(core.chatBodies).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Stop" }));
  });

  it("Esc stops a streaming answer; Esc when idle does nothing (Web 25)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["partial"], mode: "hold" };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await user.keyboard("{Escape}");
    await sendText(user, "Go");
    await screen.findByRole("button", { name: "Stop" });
    await user.keyboard("{Escape}");
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
  });

  it("Ctrl+Shift+O and Cmd+Shift+O start a new chat (Web 26)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    twoTurnChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Second answer");
    await user.keyboard("{Control>}{Shift>}o{/Shift}{/Control}");
    await waitFor(() => expect(here()).toBe("/chat"));
    expect(hereState()).toEqual({ newChat: true });
  });

  it("the composer takes focus on mount (Web 27)", async () => {
    renderChat(buildClient());
    await waitFor(() => expect(screen.getByLabelText(/^message$/i)).toHaveFocus());
  });

  it("the composer does not take focus on a coarse pointer (Web 27)", async () => {
    const mm = vi.fn().mockImplementation((q: string) => ({
      matches: q.includes("coarse"),
      media: q,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      addListener: () => undefined,
      removeListener: () => undefined,
      onchange: null,
      dispatchEvent: () => false,
    }));
    const original = window.matchMedia;
    window.matchMedia = mm as unknown as typeof window.matchMedia;
    try {
      renderChat(buildClient());
      await waitFor(() => screen.getByLabelText(/model$/i));
      expect(screen.getByLabelText(/^message$/i)).not.toHaveFocus();
    } finally {
      window.matchMedia = original;
    }
  });

  it("the announcer says one finished answer once, not per token (Web 29)", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["**Hel", "lo** there"] };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    const announcer = screen.getByTestId("chat-announcer");
    const seen: string[] = [];
    const obs = new MutationObserver(() => seen.push(announcer.textContent ?? ""));
    obs.observe(announcer, { childList: true, characterData: true, subtree: true });
    await sendText(user, "Hi");
    await waitFor(() => expect(announcer).toHaveTextContent("Lumogis answered: Hello there"));
    obs.disconnect();
    expect(seen.filter((t) => t.startsWith("Lumogis answered"))).toHaveLength(1);
  });

  it("Copy copies an answer's markdown source, also on a stopped answer (Web 32)", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [savedMessage(1, "user", "q"), savedMessage(2, "assistant", "**bold** stopped", { status: "stopped" })],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("bold");
    // LUM-1047: your question has a Copy too, so scope to the answer.
    await user.click(within(screen.getByLabelText(/assistant message/i)).getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith("**bold** stopped");
  });

  it("sources link to the document and a source with no id says it is no longer in the Library (Web 31, 48)", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "q"),
        savedMessage(2, "assistant", "a", {
          source_refs: [
            { file_path: "/lib/a.pdf", document_id: 7, snippet: "opening words" },
            { file_path: "/lib/gone.pdf", document_id: null },
            { file_path: "/lib/legacy.pdf" },
          ],
        }),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    const user = userEvent.setup();
    // LUM-1037: the sources sit inside the answer line, folded until it is tapped.
    await user.click(await screen.findByRole("button", { name: /looked at 3 files/i }));
    await user.click(await screen.findByRole("button", { name: /a\.pdf/ }));
    expect(await screen.findByText("opening words")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /open document/i })).toHaveAttribute("href", "/documents/7");
    expect(screen.getAllByText(/No longer in your Library/)).toHaveLength(1); // not on the legacy ref
  });

  it("W12: the answer line replaces the header icon, sits between the text and the actions, and links a name (LUM-1037)", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "q"),
        savedMessage(2, "assistant", "Dr. Meier will call.", {
          route: { path: "local", auto: true, model: "llama", reasons: [], kept_local_sent: false },
          source_refs: [
            { file_path: "/lib/mine.pdf", document_id: 7, whose: "yours" },
            { file_path: "/lib/house.pdf", document_id: 8, whose: "household" },
          ],
          entity_refs: [{ entity_id: "11111111-1111-4111-9111-111111111111", text: "Dr. Meier" }],
        }),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    const line = await screen.findByTestId("answer-line");
    expect(line).toHaveTextContent("At home · used 1 household item and 1 of yours");
    expect(screen.queryByTestId("route-icon")).toBeNull();
    const bubble = screen.getAllByLabelText(/assistant message/i)[0]!;
    const link = within(bubble).getByTestId("answer-entry-link");
    expect(link).toHaveAttribute("href", "/entities/11111111-1111-4111-9111-111111111111");
    const actions = within(bubble).getByRole("button", { name: "More actions" });
    expect(link.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(line.compareDocumentPosition(actions) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("W12b: a failed answer that went online keeps the where part and the warning, no counts or sources", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "q"),
        savedMessage(2, "assistant", "Partial", {
          status: "error",
          route: { path: "cloud", auto: false, model: "claude", reasons: [], kept_local_sent: true },
          source_refs: [{ file_path: "/lib/mine.pdf", document_id: 7, whose: "yours" }],
        }),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    const line = await screen.findByTestId("answer-line");
    expect(line).toHaveAttribute("data-warning", "true");
    expect(line).toHaveTextContent(/online/i);
    expect(line).not.toHaveTextContent(/used|looked at/);
    expect(line.tagName).not.toBe("BUTTON");
  });

  it("W12c: while an answer streams there is no line and no link", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["Dr. Meier "], mode: "hold" };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Who?");
    await screen.findByRole("button", { name: /stop/i });
    await waitFor(() => expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent("Dr. Meier"));
    expect(screen.queryByTestId("answer-line")).toBeNull();
    expect(screen.queryByTestId("answer-entry-link")).toBeNull();
  });

  it("a stream that goes quiet for 45 s reads as a timeout with Retry, not as Stopped (Web 23, 40)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) });
      const core = new FakeChatCore();
      core.answer = { chunks: ["part"], mode: "hold" };
      renderChat(buildClient({ core }));
      await waitFor(() => screen.getByLabelText(/model$/i));
      await sendText(user, "Go");
      await screen.findByRole("button", { name: "Stop" });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(46_000);
      });
      expect(await screen.findAllByText(/Lumogis stopped responding/)).not.toHaveLength(0);
      expect(screen.queryByText("Stopped")).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});

// ---------------------------------------------------------------------------
// LUM-1009 D15a — chat while the chat model is still downloading
// ---------------------------------------------------------------------------

describe("ChatPage — chat model still downloading (LUM-1009)", () => {
  const downloading: ModelDownload = {
    state: "downloading",
    seconds_left: 410,
    reason: null,
    items: [
      { role: "search", state: "ready", bytes_done: 1, bytes_total: 1 },
      { role: "chat", state: "downloading", bytes_done: 5, bytes_total: 20 },
    ],
  };

  it("the empty chat says it, and Send stays enabled", async () => {
    modelDownload.value = downloading;
    renderChat(buildClient({ documents: () => documentsResponse([oneDoc]), wow: wowReadyResponse }));
    expect(await screen.findByTestId("model-download-line")).toHaveTextContent(
      "Chat will be ready in about 7 minutes.",
    );
    const box = screen.getByLabelText(/^message$/i) as HTMLTextAreaElement;
    await userEvent.type(box, "hello");
    expect(screen.getByRole("button", { name: /^send/i })).toBeEnabled();
  });

  it("a failed send shows the download copy instead of 'The model is unavailable'", async () => {
    modelDownload.value = downloading;
    const user = userEvent.setup();
    renderChat(
      buildClient({
        chat: () => jsonResponse(503, { detail: { error: "llm_provider_unavailable" } }),
      }),
    );
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Hello?");
    expect(await screen.findByRole("alert")).toHaveTextContent(CHAT_MODEL_DOWNLOADING_COPY);
    expect(screen.queryByText(/The model is unavailable/)).toBeNull();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("a FAILED download is not 'still downloading': the real error stays", async () => {
    modelDownload.value = { ...downloading, state: "failed", reason: "disk_full" };
    const user = userEvent.setup();
    renderChat(
      buildClient({
        chat: () => jsonResponse(503, { detail: { error: "llm_provider_unavailable" } }),
      }),
    );
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Hello?");
    expect(await screen.findByRole("alert")).toHaveTextContent(/The model is unavailable/);
  });

  it("with the download ready the same failure shows the normal copy", async () => {
    modelDownload.value = { state: "ready", seconds_left: null, reason: null, items: [] };
    const user = userEvent.setup();
    renderChat(
      buildClient({
        chat: () => jsonResponse(503, { detail: { error: "llm_provider_unavailable" } }),
      }),
    );
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Hello?");
    expect(await screen.findByRole("alert")).toHaveTextContent(/The model is unavailable/);
  });
});


// LUM-1013: how Lumogis answered. What is NOT claimed here, because Core computes it and pytest
// proves it: `history_share` itself (B21-B23), the saved `thinking`/`steps` columns (B16-B19, I2),
// and the summary job (B24). These tests feed the page the fields Core sends and check what a
// member sees and what the page does with them.
describe("ChatPage — how Lumogis answered (LUM-1013)", () => {
  const THINKING_KEY = "lumogis-thinking-hidden";
  beforeEach(() => localStorage.removeItem(THINKING_KEY));
  afterEach(() => localStorage.removeItem(THINKING_KEY));

  const docsStep = { kind: "documents", label: "Searched your documents", count: 3 };
  const toolStep = { kind: "tool", label: "Searched your files", write: false, ran: true };

  /** A chat stream the test pushes into; `lumogis` fields ride on empty-delta chunks. */
  function controlledStream() {
    const encoder = new TextEncoder();
    let ctl!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        ctl = c;
      },
    });
    const push = (part: string) => ctl.enqueue(encoder.encode(part));
    const lumogis = (extra: Record<string, unknown>) =>
      push(
        `data: ${JSON.stringify({
          id: "chatcmpl-lumogis",
          object: "chat.completion.chunk",
          created: 1,
          model: "claude",
          choices: [{ index: 0, delta: {}, finish_reason: null }],
          lumogis: extra,
        })}\n\n`,
      );
    const end = () => {
      push(sseChunk("", "stop"));
      push("data: [DONE]\n\n");
      ctl.close();
    };
    return { body, push, lumogis, end };
  }

  it("W10/W12: thinking streams into the folded block, never into the answer, the status line or the announcer", async () => {
    const user = userEvent.setup();
    const s = controlledStream();
    renderChat(buildClient({ chat: () => sseResponse(s.body) }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Hi");

    act(() => {
      s.push(sseChunk(""));
      s.lumogis({ step: docsStep });
      s.lumogis({ thinking: "Secret " });
      s.lumogis({ thinking: "reasoning." });
    });
    const block = await screen.findByTestId("thinking-block");
    expect(within(block).getByRole("button")).toHaveTextContent("Thinking…");
    // The block's own label says "Thinking…"; the bubble's status note must not say it twice.
    expect(screen.getAllByText("Thinking…")).toHaveLength(1);
    expect(screen.queryByTestId("chat-stream-status")).toBeNull();
    expect(screen.getByTestId("chat-announcer")).not.toHaveTextContent(/Secret/);

    act(() => {
      s.push(sseChunk("The answer."));
    });
    await waitFor(() => expect(screen.getAllByLabelText(/assistant message/i)[0]).toHaveTextContent("The answer."));
    const bubble = screen.getAllByLabelText(/assistant message/i)[0]!;
    expect(within(bubble).getByRole("button", { name: "Thought it through" })).toBeInTheDocument();

    act(() => s.end());
    await waitFor(() => expect(screen.getByTestId("chat-announcer")).toHaveTextContent("Lumogis answered: The answer."));
    // The answer text and the announcement hold no thinking; the thinking is in its panel.
    expect(screen.getByTestId("chat-announcer")).not.toHaveTextContent(/Secret|reasoning/);
    expect(screen.getByTestId("thinking-text").textContent).toBe("Secret reasoning.");
    expect(screen.getByTestId("thinking-text")).toHaveAttribute("hidden");
    // The footer: the model that answered, and the step list.
    expect(within(bubble).queryByTestId("answer-model")).toBeNull(); // in the closed "More actions" menu
    await user.click(within(bubble).getByRole("button", { name: "More actions" }));
    expect(await screen.findByTestId("answer-model")).toHaveTextContent("Answered by Claude · online");
    await user.keyboard("{Escape}");
    await user.click(within(bubble).getByRole("button", { name: "Searches and tools used" }));
    expect(within(bubble).getByTestId("answer-steps")).toHaveTextContent("Searched your documents: 3 found");
    // Nothing of the thinking was written to browser storage.
    expect(JSON.stringify({ ...sessionStorage }) + JSON.stringify({ ...localStorage })).not.toMatch(/Secret/);
  });

  it("W10/W12: with the switch off there is no block, the status line says Thinking… until the first text; steps and model stay", async () => {
    localStorage.setItem(THINKING_KEY, "1");
    const user = userEvent.setup();
    const s = controlledStream();
    renderChat(buildClient({ chat: () => sseResponse(s.body) }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Hi");

    act(() => {
      s.push(sseChunk(""));
      s.lumogis({ step: toolStep });
      s.lumogis({ thinking: "Secret reasoning." });
    });
    expect(await screen.findByTestId("chat-stream-status")).toHaveTextContent("Thinking…");
    expect(screen.queryByTestId("thinking-block")).toBeNull();

    act(() => s.push(sseChunk("Done.")));
    await waitFor(() => expect(screen.getAllByLabelText(/assistant message/i)[0]).toHaveTextContent("Done."));
    expect(screen.queryByTestId("chat-stream-status")).toBeNull();
    act(() => s.end());
    const answerBubble = () => screen.getAllByLabelText(/assistant message/i)[0]!;
    await waitFor(() => within(answerBubble()).getByRole("button", { name: "More actions" }));
    await user.click(within(answerBubble()).getByRole("button", { name: "More actions" }));
    expect(await screen.findByTestId("answer-model")).toHaveTextContent("Claude · online");
    await user.keyboard("{Escape}");
    expect(screen.queryByTestId("thinking-block")).toBeNull();
    expect(screen.getByTestId("answer-steps")).toHaveTextContent("Searched your files");
    expect(screen.getAllByLabelText(/assistant message/i)[0]).not.toHaveTextContent(/Secret/);
  });

  it("W11: a reopened chat shows the thinking block, the model label and the steps of a saved answer", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      model: "ollama-mistral",
      messages: [
        savedMessage(1, "user", "What is in my notes?"),
        savedMessage(2, "assistant", "Your notes say hi.", {
          model: "ollama-mistral",
          thinking: "Looking at the notes first.",
          steps: [docsStep as never, toolStep as never],
        }),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Your notes say hi.");

    const block = screen.getByTestId("thinking-block");
    expect(within(block).getByRole("button")).toHaveTextContent("Thought it through");
    expect(within(block).getByRole("button")).toHaveAttribute("aria-expanded", "false");
    await user.click(within(screen.getAllByLabelText(/assistant message/i)[0]!).getByRole("button", { name: "More actions" }));
    expect(await screen.findByTestId("answer-model")).toHaveTextContent("Local · Ollama (mistral)");
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "Searches and tools used" }));
    const steps = screen.getByTestId("answer-steps");
    expect(steps).toHaveTextContent("Searched your documents: 3 found");
    expect(steps).toHaveTextContent("Searched your files");
    // The question has neither.
    expect(within(screen.getByLabelText(/user message/i)).queryByTestId("thinking-block")).toBeNull();
  });

  it("W11: when the saved row replaces the live turn, the thinking stays and the footer names Core's model", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = {
      chunks: ["Hello there."],
      thinking: ["Pondering ", "hard."],
      steps: [docsStep as never],
      model: "ollama-mistral",
    };
    renderChat(buildClient({ core }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Hi");

    // The live turn names the model it asked for; once the saved row replaces it, Core's own.
    const bubble = screen.getAllByLabelText(/assistant message/i)[0]!;
    await waitFor(() => within(bubble).getByRole("button", { name: "More actions" }));
    await user.click(within(bubble).getByRole("button", { name: "More actions" }));
    expect(await screen.findByTestId("answer-model")).toHaveTextContent("Local · Ollama (mistral)");
    await user.keyboard("{Escape}");
    expect(within(bubble).getByRole("button", { name: "Thought it through" })).toBeInTheDocument();
    await user.click(within(bubble).getByRole("button", { name: "Thought it through" }));
    expect(screen.getByTestId("thinking-text").textContent).toBe("Pondering hard.");
    expect(screen.getByTestId("answer-steps")).toHaveTextContent("Searched your documents: 3 found");
  });

  describe("the long-chat notice (W13, W16)", () => {
    const near = { history_dropped: 0, history_share: 0.9 };
    const over = { history_dropped: 3, history_share: 1.4 };

    it("shows the near copy, the over copy, and nothing below the threshold", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.answer = { chunks: ["ok"], context: { history_dropped: 5, history_share: 0.2 } };
      renderChat(buildClient({ core }));
      await waitFor(() => screen.getByLabelText(/model$/i));
      await sendText(user, "one");
      await waitFor(() => expect(screen.getByTestId("chat-announcer")).toHaveTextContent("Lumogis answered: ok"));
      // A dropped message alone is not a trigger.
      expect(screen.queryByTestId("long-chat-notice")).toBeNull();

      core.answer = { chunks: ["ok"], context: near };
      await sendText(user, "two");
      expect(await screen.findByTestId("long-chat-notice")).toHaveTextContent(
        "This chat is getting long. Soon Lumogis will leave out older parts of it when it answers.",
      );
    });

    it("keeps the worst state: over, then a later near, still reads over", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.answer = { chunks: ["ok"], context: over };
      renderChat(buildClient({ core }));
      await waitFor(() => screen.getByLabelText(/model$/i));
      await sendText(user, "one");
      expect(await screen.findByTestId("long-chat-notice")).toHaveTextContent("This chat is long. Lumogis now leaves out");
      core.answer = { chunks: ["ok again"], context: near };
      await sendText(user, "two");
      await waitFor(() => expect(screen.getByTestId("chat-announcer")).toHaveTextContent("Lumogis answered: ok again"));
      expect(screen.getByTestId("long-chat-notice")).toHaveTextContent("This chat is long. Lumogis now leaves out");
    });

    it("is hidden while an answer streams, and Dismiss hides it for this chat only", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.answer = { chunks: ["part"], context: near, mode: "hold" };
      renderChat(buildClient({ core }));
      await waitFor(() => screen.getByLabelText(/model$/i));
      await sendText(user, "one");
      await screen.findByText("part");
      expect(screen.queryByTestId("long-chat-notice")).toBeNull();
      await user.click(screen.getByRole("button", { name: "Stop" }));
      const notice = await screen.findByTestId("long-chat-notice");

      await user.click(within(notice).getByRole("button", { name: "Dismiss" }));
      expect(screen.queryByTestId("long-chat-notice")).toBeNull();

      // Another chat that is long shows its own notice.
      await user.click(screen.getAllByRole("button", { name: /new chat/i })[0]!);
      await waitFor(() => expect(here()).toBe("/chat"));
      core.answer = { chunks: ["ok"], context: near };
      await sendText(user, "other chat");
      expect(await screen.findByTestId("long-chat-notice")).toBeInTheDocument();
    });

    it("W16: Start a new chat with a summary opens a new chat that starts with the seed, on the same model", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.addChat(CHAT_ID, {
        title: "Roof",
        model: "ollama-mistral",
        messages: [savedMessage(1, "user", "Roof Q"), savedMessage(2, "assistant", "Roof A")],
      });
      core.answer = { chunks: ["more"], context: over };
      core.summariseStatus = "up_to_date";
      core.continueSeed = [{ role: "user", content: "[Prior conversation context]\nSummary: two roof quotes" }];
      renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Roof A");
      await sendText(user, "Another question");
      const notice = await screen.findByTestId("long-chat-notice");
      expect(core.chatBodies[0]!.model).toBe("ollama-mistral");

      await user.click(within(notice).getByRole("button", { name: "Start a new chat with a summary" }));
      await waitFor(() => expect(here()).toBe("/chat"));
      expect(core.continueBodies).toEqual([{ summary_only: true }]);
      // The notice asked for the summary itself; leaving did not ask a second time.
      expect(core.summarised).toEqual([CHAT_ID]);
      expect(await screen.findByText(/Prior conversation context/)).toBeInTheDocument();
      expect(screen.queryByTestId("long-chat-notice")).toBeNull();

      core.answer = { chunks: ["fresh"] };
      await sendText(user, "What now?");
      await waitFor(() => expect(core.chatBodies).toHaveLength(2));
      const body = core.chatBodies[1]!;
      expect(body.conversation_id).not.toBe(CHAT_ID);
      expect(body.model).toBe("ollama-mistral");
      expect((body.messages as Array<{ content: string }>).map((m) => m.content)).toEqual([
        "[Prior conversation context]\nSummary: two roof quotes",
        "What now?",
      ]);
    });

    it("a refused carry-over shows the failure copy and New chat starts a plain new chat", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.answer = { chunks: ["ok"], context: over };
      core.summariseStatus = "up_to_date";
      core.continueRefusal = { status: 409, body: { detail: { error: "summary_not_ready" } } };
      renderChat(buildClient({ core }));
      await waitFor(() => screen.getByLabelText(/model$/i));
      await sendText(user, "one");
      const notice = await screen.findByTestId("long-chat-notice");
      await user.click(within(notice).getByRole("button", { name: "Start a new chat with a summary" }));
      expect(await within(notice).findByRole("alert")).toHaveTextContent("Couldn't summarise this chat yet.");
      expect(here()).toMatch(/^\/chat\/[0-9a-f-]+$/);

      await user.click(within(notice).getByRole("button", { name: "New chat" }));
      await waitFor(() => expect(here()).toBe("/chat"));
      expect(await screen.findByTestId("chat-home")).toBeInTheDocument();
    });
  });
});


// ── LUM-1014: versions, fork, export, temporary chat ──────────────────────────────────────────

/**
 * A core that also answers `…/branch` and `…/fork`. A chat's versions are given as whole shown
 * paths by the id of the message to switch to; Core computes the real tree (pytest).
 */
class VersionedCore extends FakeChatCore {
  branchPaths = new Map<string, ConversationMessage[]>();
  branchBodies: Array<Record<string, unknown>> = [];
  forkBodies: Array<Record<string, unknown>> = [];
  branchStatus: { status: number; code: string } | null = null;

  override handle(url: URL, init?: RequestInit): Response | Promise<Response> | undefined {
    const m = /^\/api\/v1\/conversations\/([^/]+)\/(branch|fork)$/.exec(url.pathname);
    if (m === null || init?.method !== "POST") return super.handle(url, init);
    const body = JSON.parse(String(init.body)) as Record<string, unknown>;
    if (m[2] === "branch") {
      this.branchBodies.push(body);
      if (this.branchStatus !== null) {
        return jsonResponse(this.branchStatus.status, { detail: { error: this.branchStatus.code } });
      }
      const path = this.branchPaths.get(String(body.message_id));
      if (path === undefined) return jsonResponse(404, { detail: { error: "message_not_found" } });
      this.chats.get(m[1]!)!.messages = path;
      return jsonResponse(200, this.detail(m[1]!));
    }
    this.forkBodies.push(body);
    const forkId = "99999999-9999-4999-8999-999999999999";
    this.addChat(forkId, { title: "A chat (fork)", messages: [savedMessage(1, "user", "First question")] });
    return jsonResponse(201, {
      conversation_id: forkId,
      title: "A chat (fork)",
      summary: "",
      ended_at: "2026-11-23T10:00:00Z",
      scope: "personal",
      message_count: 1,
    });
  }
}

const Q1 = savedMessage(1, "user", "Original question", { siblings: [], siblings_differ: true });
function editedChat(core: VersionedCore): void {
  // Two versions of the question: the older (seq 1) and the edited one (seq 3), which is shown.
  const older = savedMessage(1, "user", "Original question", { siblings: [savedMessage(1, "user", "").message_id, savedMessage(3, "user", "").message_id], siblings_differ: true });
  const newer = savedMessage(3, "user", "Edited question", { siblings: older.siblings, siblings_differ: true });
  core.addChat(CHAT_ID, { messages: [newer, savedMessage(4, "assistant", "Answer to the edit")] });
  core.branchPaths.set(older.message_id, [older, savedMessage(2, "assistant", "Answer to the original")]);
  core.branchPaths.set(newer.message_id, [newer, savedMessage(4, "assistant", "Answer to the edit")]);
}

describe("ChatPage — versions, fork, export (LUM-1014)", () => {
  it("an edited question shows ‹ 2/2 ›; previous switches through POST /branch and draws the returned chat", async () => {
    const user = userEvent.setup();
    const core = new VersionedCore();
    editedChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Answer to the edit");
    expect(screen.getByText("Version 2 of 2")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Previous version" }));
    expect(await screen.findByText("Answer to the original")).toBeInTheDocument();
    expect(core.branchBodies).toEqual([{ message_id: savedMessage(1, "user", "").message_id }]);
    expect(screen.queryByText("Answer to the edit")).not.toBeInTheDocument();
    expect(Q1).toBeDefined();
  });

  it("regenerated answers carry the arrows on the answer, not on the question", async () => {
    const core = new VersionedCore();
    const ids = [savedMessage(1, "user", "").message_id, savedMessage(3, "user", "").message_id];
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(3, "user", "Same question", { siblings: ids, siblings_differ: false }),
        savedMessage(4, "assistant", "Second try"),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Second try");
    const [question, answer] = screen.getAllByRole("article");
    expect(within(question!).queryByText("Version 2 of 2")).toBeNull();
    expect(within(answer!).getByText("Answer 2 of 2")).toBeInTheDocument();
  });

  it("a mixed group (an edit and a regenerate) puts the arrows on the question: Version 3/3", async () => {
    const core = new VersionedCore();
    const ids = [1, 3, 5].map((n) => savedMessage(n, "user", "").message_id);
    core.addChat(CHAT_ID, {
      messages: [savedMessage(5, "user", "Third", { siblings: ids, siblings_differ: true }), savedMessage(6, "assistant", "Done")],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Done");
    expect(screen.getByText("Version 3 of 3")).toBeInTheDocument();
    expect(screen.queryByText(/^Answer \d of \d$/)).toBeNull();
  });

  it("a 409 answer_in_progress on a switch refetches and says so", async () => {
    const user = userEvent.setup();
    const core = new VersionedCore();
    editedChat(core);
    core.branchStatus = { status: 409, code: "answer_in_progress" };
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Answer to the edit");
    const before = core.detailGets.length;
    await user.click(screen.getByRole("button", { name: "Previous version" }));
    expect(await screen.findByText(/still writing this answer/)).toBeInTheDocument();
    await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(before));
  });

  it("Fork from here is on a finished answer only; it posts to /fork and opens the new chat", async () => {
    const user = userEvent.setup();
    const core = new VersionedCore();
    twoTurnChat(core);
    core.chats.set(CHAT_ID, { ...core.chats.get(CHAT_ID)!, messages: core.chats.get(CHAT_ID)!.messages });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Second answer");
    // Fork lives in each answer's "More actions" menu (LUM-1047): one trigger per answer, none on questions.
    const more = screen.getAllByRole("button", { name: "More actions" });
    expect(more).toHaveLength(2);
    await user.click(more[0]!);
    expect(await screen.findAllByRole("menuitem", { name: "Fork from here" })).toHaveLength(1);
    await user.click(screen.getByRole("menuitem", { name: "Fork from here" }));
    await waitFor(() => expect(here()).toBe("/chat/99999999-9999-4999-8999-999999999999"));
    expect(core.forkBodies).toEqual([{ message_id: savedMessage(2, "assistant", "").message_id }]);
  });

  it("Regenerate of an answer whose steps ran a write asks first; Cancel sends nothing, Regenerate sends the replace", async () => {
    const user = userEvent.setup();
    const core = new VersionedCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "Mail the plumber"),
        savedMessage(2, "assistant", "Done", {
          steps: [{ kind: "tool", label: "Sent an email", tool: "email.send", write: true, ran: true }],
        }),
      ],
    });
    core.answer = { chunks: ["Again"] };
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Done");
    await user.click(screen.getByRole("button", { name: "Regenerate" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("Run this again?")).toBeInTheDocument();
    expect(within(dialog).getByText(/This answer sent an email\./)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(core.chatBodies).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Regenerate" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Regenerate" }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.replaces_message_id).toBe(savedMessage(1, "user", "").message_id);
  });

  it("Retry of a saved question whose failed answer ran a write asks first, labelled Retry", async () => {
    // Added at /verify-plan: plan §W (Retry of such a saved question opens the confirm too).
    const user = userEvent.setup();
    const core = new VersionedCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "Mail the plumber"),
        savedMessage(2, "assistant", "Sending", {
          status: "error",
          steps: [{ kind: "tool", label: "Sent an email", write: true, ran: true }],
        }),
      ],
    });
    core.answer = { chunks: ["Again"] };
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Sending");
    await user.click(screen.getByRole("button", { name: "Retry" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(core.chatBodies).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.replaces_message_id).toBe(savedMessage(1, "user", "").message_id);
  });

  it.each([
    ["after the confirmation", [{ kind: "tool" as const, label: "Sent an email", write: true, ran: true }]],
    ["at once", []],
  ])("Regenerate sends nothing when another question is newest by now (%s)", async (_, steps) => {
    const user = userEvent.setup();
    const core = new VersionedCore();
    core.addChat(CHAT_ID, {
      messages: [savedMessage(1, "user", "Mail the plumber"), savedMessage(2, "assistant", "Done", { steps })],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Done");
    // Another device sent a turn this tab has not seen.
    core.chats.get(CHAT_ID)!.messages.push(
      savedMessage(3, "user", "Order the parts"),
      savedMessage(4, "assistant", "Ordered", {
        steps: [{ kind: "tool", label: "Ordered the parts", write: true, ran: true }],
      }),
    );

    await user.click(screen.getByRole("button", { name: "Regenerate" }));
    if (steps.length > 0) {
      await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Regenerate" }));
    }

    expect(await screen.findByRole("alert")).toHaveTextContent(STALE_HISTORY_COPY);
    expect(await screen.findByText("Ordered")).toBeInTheDocument();
    expect(core.chatBodies).toHaveLength(0);
  });

  it("Edit of a question whose answer ran a write asks first; Cancel keeps the edit box and its text", async () => {
    const user = userEvent.setup();
    const core = new VersionedCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "Mail the plumber"),
        savedMessage(2, "assistant", "Done", {
          steps: [{ kind: "tool", label: "Sent an email", write: true, ran: true }],
        }),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Done");
    await user.click(screen.getByRole("button", { name: "Edit" }));
    const box = screen.getByDisplayValue("Mail the plumber");
    await user.type(box, " today");
    await user.click(within(box.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByRole("button", { name: "Send edit" })).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(core.chatBodies).toHaveLength(0);
    expect(screen.getByDisplayValue("Mail the plumber today")).toBeInTheDocument();
  });

  it("Export builds Markdown from the shown path and hands it to the download helper", async () => {
    const user = userEvent.setup();
    const core = new VersionedCore();
    core.addChat(CHAT_ID, {
      title: "Roof quote",
      messages: [
        savedMessage(1, "user", "What is the quote?"),
        savedMessage(2, "assistant", "2400 euros.", {
          thinking: "SECRET-THINKING",
          source_refs: [{ file_path: "/lib/00000000000000000000000000000000_quote.pdf", document_id: 5, page_start: 2 }],
        }),
      ],
    });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    await user.click(screen.getByRole("button", { name: "Chat options" }));
    await user.click(await screen.findByRole("menuitem", { name: "Markdown (.md)" }));
    expect(downloaded).toHaveLength(1);
    expect(downloaded[0]!.name).toBe("Roof quote.md");
    const text = await new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(downloaded[0]!.blob);
    });
    expect(text).toContain("# Roof quote");
    expect(text).toContain("Sources: quote.pdf (p. 2)");
    expect(text).not.toContain("SECRET-THINKING");
  });
});

describe("ChatPage — temporary chat (LUM-1014)", () => {
  const sseOk = (text: string): Response =>
    sseResponse(sseStreamFrom([sseChunk(text), sseChunk("", "stop"), "data: [DONE]\n\n"]));

  async function openTemporary(cfg: RouterCfg = {}) {
    const bodies: Array<Record<string, unknown>> = [];
    let n = 0;
    const answers = ["First answer", "Second answer", "Third answer"];
    const { client, fetchImpl } = buildClientWithSpy({
      ...cfg,
      chat: (init) => {
        bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
        return sseOk(answers[n++] ?? "More");
      },
    });
    const view = renderChat(client, undefined, { path: "/chat/temporary" });
    await screen.findByTestId("temporary-chat-banner");
    return { bodies, fetchImpl, view };
  }

  it("sends no conversation id, keeps both turns on screen, stays at /chat/temporary and writes no draft", async () => {
    const user = userEvent.setup();
    const setDraftSpy = vi.spyOn(drafts, "setDraft");
    setLastOpenConversationId("c1"); // the "reopen the last chat" effect must not fire here
    const core = new FakeChatCore();
    core.addChat("c1", { messages: [savedMessage(1, "user", "Saved one"), savedMessage(2, "assistant", "Saved answer")] });
    const { bodies } = await openTemporary({ core });
    expect(here()).toBe("/chat/temporary");

    await sendText(user, "First question");
    await screen.findByText("First answer");
    await sendText(user, "Second question");
    await screen.findByText("Second answer");

    expect(screen.getByText("First question")).toBeInTheDocument();
    expect(screen.getByText("First answer")).toBeInTheDocument();
    expect(here()).toBe("/chat/temporary");
    expect(Object.keys(bodies[0]!).sort()).toEqual(["messages", "model", "stream"]);
    expect(Object.keys(bodies[1]!).sort()).toEqual(["history_from_home", "messages", "model", "stream"]);
    expect(bodies[1]!.messages).toEqual([
      { role: "user", content: "First question" },
      { role: "assistant", content: "First answer" },
      { role: "user", content: "Second question" },
    ]);
    expect(core.chatBodies).toHaveLength(0);
    expect(setDraftSpy).not.toHaveBeenCalled();
    expect(await getDraft(makeChatDraftKey("c1"))).toBeUndefined();
  });

  it("LUM-1188: a model error shows its sentence once under the question, with Retry", async () => {
    const user = userEvent.setup();
    const sentence = "The model could not answer.";
    const flagged = `data: ${JSON.stringify({
      choices: [{ index: 0, delta: { content: sentence }, finish_reason: null }],
      lumogis: { error: true },
    })}\n\n`;
    const { client } = buildClientWithSpy({
      chat: () => sseResponse(sseStreamFrom([flagged, "data: [DONE]\n\n"])),
    });
    renderChat(client, undefined, { path: "/chat/temporary" });
    await screen.findByTestId("temporary-chat-banner");

    await sendText(user, "Hello");

    const bubble = await screen.findByLabelText(/assistant message/i);
    await waitFor(() => expect(bubble).toHaveAttribute("data-status", "error"));
    expect(within(bubble).getAllByText(sentence)).toHaveLength(1);
    expect(within(bubble).getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.queryByText("Not sent")).not.toBeInTheDocument();
    // LUM-1191: and no error line repeats it.
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("LUM-1191: Stop while an action runs keeps the turn, says so, and asking again asks first", async () => {
    const user = userEvent.setup();
    const started = `data: ${JSON.stringify({
      choices: [{ index: 0, delta: {}, finish_reason: null }],
      lumogis: { action_started: true },
    })}\n\n`;
    let sends = 0;
    const { client } = buildClientWithSpy({
      chat: (init) => {
        sends += 1;
        return sseResponse(
          new ReadableStream<Uint8Array>({
            start(c) {
              c.enqueue(new TextEncoder().encode(started));
              init!.signal!.addEventListener("abort", () => c.error(new DOMException("aborted", "AbortError")));
            },
          }),
        );
      },
    });
    renderChat(client, undefined, { path: "/chat/temporary" });
    await screen.findByTestId("temporary-chat-banner");
    await sendText(user, "Turn the light off");
    // Let the event be read before Stop.
    await new Promise((r) => setTimeout(r, 30));
    await user.click(await screen.findByRole("button", { name: /stop/i }));

    const bubble = await screen.findByLabelText(/assistant message/i);
    await waitFor(() => expect(bubble).toHaveAttribute("data-status", "stopped"));
    expect(bubble).toHaveTextContent("An action may already have run. Check before you ask again.");
    expect((screen.getByLabelText(/^message$/i) as HTMLTextAreaElement).value).toBe("");

    await user.click(within(bubble).getByRole("button", { name: "Retry" }));
    await screen.findByRole("alertdialog");
    expect(sends).toBe(1);
  });

  it("has no paperclip, says attachments are off, and offers no Fork or Pin", async () => {
    const user = userEvent.setup();
    await openTemporary();
    expect(screen.queryByRole("button", { name: /attach/i })).toBeNull();
    expect(screen.getAllByText(/Attachments are off in a temporary chat/).length).toBeGreaterThan(0);
    await sendText(user, "Hello");
    await screen.findByText("First answer");
    // Fork would be a menuitem inside "More actions", which exists only when there is a model to name.
    const more = screen.queryAllByRole("button", { name: "More actions" });
    if (more.length > 0) {
      await user.click(more[0]!);
      expect(screen.queryByRole("menuitem", { name: "Fork from here" })).toBeNull();
      await user.keyboard("{Escape}");
    }
    expect(screen.queryByRole("menuitem", { name: /^Pin/ })).toBeNull();
    // Copy (on the question and on the answer), Regenerate and Edit are there, with no saved chat id.
    expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(2);
    expect(within(screen.getByLabelText(/assistant message/i)).getByRole("button", { name: "Copy" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Regenerate" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Edit" })).toBeEnabled();
  });

  it("Edit truncates the local thread and resends with the history of what remains", async () => {
    const user = userEvent.setup();
    const { bodies } = await openTemporary();
    await sendText(user, "Q one");
    await screen.findByText("First answer");
    await sendText(user, "Q two");
    await screen.findByText("Second answer");
    await user.click(screen.getAllByRole("button", { name: "Edit" })[1]!);
    const box = screen.getByDisplayValue("Q two");
    await user.clear(box);
    await user.type(box, "Q two edited");
    await user.click(within(box.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));
    await screen.findByText("Third answer");
    expect(bodies[2]!.messages).toEqual([
      { role: "user", content: "Q one" },
      { role: "assistant", content: "First answer" },
      { role: "user", content: "Q two edited" },
    ]);
    expect(screen.queryByText("Second answer")).not.toBeInTheDocument();
  });

  it("registers beforeunload only while there are turns, and removes it on unmount", async () => {
    // VERIFY-PLAN: updated to match implementation — the test asserted nothing about removal.
    const user = userEvent.setup();
    const add = vi.spyOn(window, "addEventListener");
    const remove = vi.spyOn(window, "removeEventListener");
    const { view } = await openTemporary();
    const added = () => add.mock.calls.filter((c) => c[0] === "beforeunload");
    expect(added()).toHaveLength(0);
    await sendText(user, "Hello");
    await screen.findByText("First answer");
    expect(added().length).toBeGreaterThan(0);
    const handler = added().at(-1)![1];
    view.unmount();
    expect(remove.mock.calls.some((c) => c[0] === "beforeunload" && c[1] === handler)).toBe(true);
  });

  it("New chat with turns asks first; declining stays, accepting leaves for /chat", async () => {
    const user = userEvent.setup();
    await openTemporary();
    await sendText(user, "Hello");
    await screen.findByText("First answer");
    await user.click(screen.getAllByRole("button", { name: "New chat" })[0]!);
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Leave this temporary chat?");
    expect(dialog).toHaveTextContent(/not saved and will be gone/);
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(here()).toBe("/chat/temporary");
    await user.click(screen.getAllByRole("button", { name: "New chat" })[0]!);
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Leave" }));
    await waitFor(() => expect(here()).toBe("/chat"));
  });

  it("a turn that finishes while the leave dialog is open stays after Cancel and is discarded by Leave", async () => {
    const user = userEvent.setup();
    const encoder = new TextEncoder();
    let live!: ReadableStreamDefaultController<Uint8Array>;
    let n = 0;
    const { client } = buildClientWithSpy({
      chat: () => {
        n += 1;
        if (n === 1) return sseOk("First answer");
        return sseResponse(
          new ReadableStream<Uint8Array>({
            start(controller) {
              live = controller;
            },
          }),
        );
      },
    });
    renderChat(client, undefined, { path: "/chat/temporary" });
    await screen.findByTestId("temporary-chat-banner");
    await sendText(user, "First question");
    await screen.findByText("First answer");
    await sendText(user, "Second question");
    await waitFor(() => expect(live).toBeDefined());

    await user.click(screen.getAllByRole("button", { name: "New chat" })[0]!);
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent(/not saved and will be gone/);

    // The answer finishes while the dialog is up.
    live.enqueue(encoder.encode(sseChunk("Second answer")));
    live.enqueue(encoder.encode(sseChunk("", "stop")));
    live.enqueue(encoder.encode("data: [DONE]\n\n"));
    live.close();
    await screen.findByText("Second answer");

    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(screen.getByText("Second answer")).toBeInTheDocument();
    expect(here()).toBe("/chat/temporary");

    await user.click(screen.getAllByRole("button", { name: "New chat" })[0]!);
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Leave" }));
    await waitFor(() => expect(here()).toBe("/chat"));
    expect(screen.queryByText("Second answer")).not.toBeInTheDocument();
  });

  it("round trip through the real routes: the temporary thread never shows in a saved chat, and a new one starts empty", async () => {
    const user = userEvent.setup();
    await openTemporary();
    await sendText(user, "Secret question");
    await screen.findByText("First answer");
    await user.click(screen.getAllByRole("button", { name: "New chat" })[0]!);
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Leave" }));
    await waitFor(() => expect(here()).toBe("/chat"));
    expect(screen.queryByText("Secret question")).not.toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "Temporary chat" })[0]!);
    await waitFor(() => expect(here()).toBe("/chat/temporary"));
    expect(await screen.findByTestId("temporary-chat-banner")).toBeInTheDocument();
    expect(screen.queryByText("Secret question")).not.toBeInTheDocument();
  });

  it("Regenerate of a local answer whose steps ran a write opens the confirm; Cancel sends nothing", async () => {
    const user = userEvent.setup();
    const step = { kind: "tool", label: "Sent an email", write: true, ran: true };
    let sends = 0;
    const { client } = buildClientWithSpy({
      chat: () =>
        (sends++, sseResponse(
          sseStreamFrom([
            `data: ${JSON.stringify({
              id: "c",
              object: "chat.completion.chunk",
              created: 1,
              model: "claude",
              lumogis: { step },
              choices: [{ index: 0, delta: {}, finish_reason: null }],
            })}\n\n`,
            sseChunk("Mailed it"),
            sseChunk("", "stop"),
            "data: [DONE]\n\n",
          ]),
        )),
    });
    renderChat(client, undefined, { path: "/chat/temporary" });
    await screen.findByTestId("temporary-chat-banner");
    await sendText(user, "Mail the plumber");
    await screen.findByText("Mailed it");
    expect(sends).toBe(1);
    await user.click(screen.getByRole("button", { name: "Regenerate" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(sends).toBe(1);
    expect(screen.getByText("Mailed it")).toBeInTheDocument();
  });
});

// ── LUM-1047: calm chat, top bar, quiet messages, icon row, thumbs ─────────────────────────────────

describe("ChatPage — polish part A (LUM-1047)", () => {
  async function openTemporary() {
    let n = 0;
    const answers = ["First answer", "Second answer"];
    const client = buildClient({
      chat: () =>
        sseResponse(sseStreamFrom([sseChunk(answers[n++] ?? "More"), sseChunk("", "stop"), "data: [DONE]\n\n"])),
    });
    renderChat(client, undefined, { path: "/chat/temporary" });
    await screen.findByTestId("temporary-chat-banner");
  }

  beforeEach(() => localStorage.removeItem("lumogis-chat-saved-note-seen"));
  afterEach(() => localStorage.removeItem("lumogis-chat-saved-note-seen"));

  const savedChat = (core: FakeChatCore, over: Partial<Parameters<FakeChatCore["addChat"]>[1]> = {}) =>
    core.addChat(CHAT_ID, {
      title: "Roof quote",
      messages: [savedMessage(1, "user", "What is the quote?"), savedMessage(2, "assistant", "2400 euros.")],
      ...over,
    });

  it("shows the saved-chats note until the first send, then never again on this device", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    const { unmount } = renderChat(buildClient({ core }));
    await screen.findByRole("combobox", { name: "Model" });
    expect(screen.getByText(help.chat.history)).toBeInTheDocument();
    await sendText(user, "Hi");
    await waitFor(() => expect(screen.queryByText(help.chat.history)).toBeNull());
    expect(localStorage.getItem("lumogis-chat-saved-note-seen")).toBe("1");
    unmount();
    renderChat(buildClient({ core: new FakeChatCore() }));
    await screen.findByRole("combobox", { name: "Model" });
    expect(screen.queryByText(help.chat.history)).toBeNull();
  });

  it("message headers carry a time and no names", async () => {
    const core = new FakeChatCore();
    savedChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    for (const article of screen.getAllByRole("article")) {
      const header = article.querySelector("header")!;
      expect(header.textContent ?? "").not.toMatch(/Lumogis|You/);
      expect(header.querySelector("time")).toHaveAttribute("datetime");
    }
  });

  it("your messages have Copy too", async () => {
    const core = new FakeChatCore();
    savedChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    expect(within(screen.getByLabelText(/user message/i)).getByRole("button", { name: "Copy" })).toBeInTheDocument();
  });

  it("a touch tap on a question shows its Copy and Edit row; a mouse click does not", async () => {
    const core = new FakeChatCore();
    savedChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    const question = screen.getByLabelText(/user message/i);
    const row = () => within(question).getByTestId("message-actions");
    const bubble = within(question).getByText("What is the quote?");
    expect(row()).toHaveAttribute("data-revealed", "false");
    fireEvent.pointerDown(bubble, { pointerType: "mouse" });
    fireEvent.click(bubble);
    expect(row()).toHaveAttribute("data-revealed", "false");
    fireEvent.pointerDown(bubble, { pointerType: "touch" });
    fireEvent.pointerUp(bubble, { pointerType: "touch" });
    fireEvent.click(bubble);
    expect(row()).toHaveAttribute("data-revealed", "true");
  });

  it("a long press reveals the row and the click that follows does not hide it again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const core = new FakeChatCore();
      savedChat(core);
      renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("2400 euros.");
      const question = screen.getByLabelText(/user message/i);
      const bubble = within(question).getByText("What is the quote?");
      fireEvent.pointerDown(bubble, { pointerType: "touch", clientX: 5, clientY: 5 });
      await act(async () => {
        vi.advanceTimersByTime(500);
      });
      fireEvent.pointerUp(bubble, { pointerType: "touch" });
      fireEvent.click(bubble);
      expect(within(question).getByTestId("message-actions")).toHaveAttribute("data-revealed", "true");
    } finally {
      vi.useRealTimers();
    }
  });

  it("thumbs on a saved answer save with PUT and clear with DELETE, and revert on a failure", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    const answerId = savedMessage(2, "assistant", "").message_id;
    const good = () => within(screen.getByLabelText(/assistant message/i)).getByRole("button", { name: "Good answer" });
    await user.click(good());
    await waitFor(() => expect(good()).toHaveAttribute("aria-pressed", "true"));
    expect(core.ratingCalls).toEqual([{ method: "PUT", messageId: answerId, rating: "up" }]);
    await user.click(good());
    await waitFor(() => expect(good()).toHaveAttribute("aria-pressed", "false"));
    expect(core.ratingCalls.at(-1)).toEqual({ method: "DELETE", messageId: answerId, rating: null });

    core.ratingFailure = 503;
    await user.click(good());
    await waitFor(() => expect(core.ratingCalls).toHaveLength(3));
    await waitFor(() => expect(good()).toHaveAttribute("aria-pressed", "false"));
  });

  it("no thumbs in a temporary chat", async () => {
    const user = userEvent.setup();
    await openTemporary();
    await sendText(user, "Hello");
    await screen.findByText("First answer");
    expect(screen.queryByRole("button", { name: "Good answer" })).toBeNull();
  });

  it("Chat options lists Export, Rename, Pin and Delete for your own saved chat", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    await user.click(screen.getByRole("button", { name: "Chat options" }));
    for (const name of ["Markdown (.md)", "Plain text (.txt)", "Rename", "Pin", "Delete chat"]) {
      expect(await screen.findByRole("menuitem", { name })).toBeInTheDocument();
    }
    expect(screen.queryByRole("menuitem", { name: "Share with household" })).toBeNull();
  });

  const LINE = "This chat is archived. Writing in it brings it back.";

  it("Archive from Chat options keeps the chat open with a line, and Bring back removes it", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    expect(screen.queryByText(LINE)).toBeNull();

    await user.click(screen.getByRole("button", { name: "Chat options" }));
    await user.click(await screen.findByRole("menuitem", { name: "Archive" }));
    expect(await screen.findByText(LINE)).toBeInTheDocument();
    expect(here()).toBe(`/chat/${CHAT_ID}`);
    expect(screen.getByText("2400 euros.")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Chat options" }));
    expect(await screen.findByRole("menuitem", { name: "Bring back" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /^(Pin|Unpin|Archive)$/ })).toBeNull();
    await user.keyboard("{Escape}");

    await user.click(within(screen.getByTestId("chat-archived-line")).getByRole("button", { name: "Bring back" }));
    await waitFor(() => expect(screen.queryByText(LINE)).toBeNull());
    expect(core.archiveCalls).toEqual([{ archived: true }, { archived: false }]);
  });

  it("writing in an archived chat removes the line, during the answer and after it", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core);
    core.chats.get(CHAT_ID)!.archived = true;
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    expect(await screen.findByText(LINE)).toBeInTheDocument();

    // The read after the answer never lands, so only what the page knows is shown.
    core.detailMode = "hang";
    await sendText(user, "And the gutters?");
    await screen.findByText("ok");
    await waitFor(() => expect(screen.getByRole("button", { name: /send/i })).toBeInTheDocument());
    expect(screen.queryByText(LINE)).toBeNull();
  });

  it("the archived line is not shown while an answer streams, nor on a read-only chat", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core);
    core.answer = { chunks: ["Thinking about it"], mode: "hold" };
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    await sendText(user, "And the gutters?");
    await screen.findByText("Thinking about it");
    // Archived from the top bar while the answer is written: it stays archived, the line waits.
    await user.click(screen.getByRole("button", { name: "Chat options" }));
    await user.click(await screen.findByRole("menuitem", { name: "Archive" }));
    await user.click(await screen.findByRole("button", { name: "Chat options" }));
    expect(await screen.findByRole("menuitem", { name: "Bring back" })).toBeInTheDocument();
    expect(screen.queryByText(LINE)).toBeNull();
  });

  it("a summary-only chat offers no Pin or Archive, which Core refuses", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core, { messages: [], summary: "A summary" });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    // The title is there once the chat has been read.
    await screen.findByText("Roof quote");
    await user.click(screen.getByRole("button", { name: "Chat options" }));
    expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Delete chat" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /^(Pin|Unpin|Archive|Bring back)$/ })).toBeNull();
  });

  it("the chat lists are read again as soon as Core saves the question of an archived chat", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core);
    core.chats.get(CHAT_ID)!.archived = true;
    core.answer = { chunks: ["Thinking about it"], mode: "hold" };
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText(LINE);
    const listGets = core.listGets;
    const detailGets = core.detailGets.length;

    await sendText(user, "And the gutters?");
    await screen.findByText("Thinking about it");
    await waitFor(() => expect(core.listGets).toBeGreaterThan(listGets));
    // The chat being answered is not read again.
    expect(core.detailGets).toHaveLength(detailGets);
  });

  it("a read-only chat shows no archived line", async () => {
    const core = new FakeChatCore();
    savedChat(core, { readOnly: true, isOwner: false, summary: "A summary", archived: true });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("A summary");
    expect(screen.queryByText(LINE)).toBeNull();
  });

  it("a shared read-only chat has no Chat options", async () => {
    const core = new FakeChatCore();
    savedChat(core, { readOnly: true, isOwner: false, summary: "A summary" });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByLabelText("Chat");
    // LUM-1048: with the chat list in the sidebar the top bar has no "Start a new chat";
    // the list's "New chat" pill is the rendered-page signal instead.
    await waitFor(() => expect(screen.getByRole("button", { name: "New chat" })).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: "Chat options" })).toBeNull();
  });

  it("a temporary chat offers only Export in Chat options", async () => {
    const user = userEvent.setup();
    await openTemporary();
    await sendText(user, "Hello");
    await screen.findByText("First answer");
    await user.click(screen.getByRole("button", { name: "Chat options" }));
    expect(await screen.findByRole("menuitem", { name: "Markdown (.md)" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Rename" })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: "Delete chat" })).toBeNull();
  });

  it("the title pill renames the chat", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core);
    const { client, fetchImpl } = buildClientWithSpy({ core });
    renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    const pill = screen.getByRole("button", { name: "Rename chat" });
    expect(pill).toHaveAccessibleDescription("Roof quote");
    await user.click(pill);
    const box = screen.getByRole("textbox", { name: "Chat title" });
    await user.clear(box);
    await user.type(box, "  New roof title  {Enter}");
    await waitFor(() =>
      expect(
        fetchImpl.mock.calls.some(
          ([u, init]) =>
            String(u).endsWith(`/api/v1/conversations/${CHAT_ID}`) &&
            init?.method === "PUT" &&
            JSON.parse(String(init.body)).title === "New roof title",
        ),
      ).toBe(true),
    );
  });

  it("deleting the open chat from Chat options leaves it", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core);
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    await user.click(screen.getByRole("button", { name: "Chat options" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete chat" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete chat" }));
    await waitFor(() => expect(core.deleted.has(CHAT_ID)).toBe(true));
    await waitFor(() => expect(here()).toBe("/chat"));
  });

  it("Share with household in Chat options opens the share dialog", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedChat(core, { canShare: true });
    renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("2400 euros.");
    await user.click(screen.getByRole("button", { name: "Chat options" }));
    await user.click(await screen.findByRole("menuitem", { name: "Share with household" }));
    expect(await screen.findByRole("dialog", { name: "Share with household" })).toBeInTheDocument();
  });
});

// ── LUM-1041: suggested follow-up questions ────────────────────────────────────────────
// Browser-side rules only: when the page asks, what it sends, when it aborts, where the block
// shows and what a tap does. The suggestion text is Core's (pytest proves how it is made).

interface FollowUpCall {
  body: { model: string; question: string; answer: string };
  signal: AbortSignal | undefined;
  answer(items: string[]): void;
}

/** `/chat/followups` calls stay pending until the test answers them; an abort rejects. */
function pendingFollowUps(): { calls: FollowUpCall[]; handler: (init?: RequestInit) => Promise<Response> } {
  const calls: FollowUpCall[] = [];
  const handler = (init?: RequestInit) =>
    new Promise<Response>((resolve, reject) => {
      const signal = init?.signal ?? undefined;
      signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      calls.push({
        body: JSON.parse(String(init?.body)),
        signal,
        answer: (items) => resolve(jsonResponse(200, { suggestions: items, skipped: null })),
      });
    });
  return { calls, handler };
}

const followUpsGroup = () => screen.queryByRole("group", { name: "Suggested follow-ups" });

describe("ChatPage — suggested follow-ups (LUM-1041)", () => {
  beforeEach(() => localStorage.removeItem("lumogis-followups-hidden"));

  async function answeredOnce(cfg: RouterCfg = {}, items = ["What does it cover?", "When is it due?"]) {
    const user = userEvent.setup();
    const core = cfg.core ?? new FakeChatCore();
    const fu = pendingFollowUps();
    const { client, fetchImpl } = buildClientWithSpy({ ...cfg, core, followups: fu.handler });
    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "When is the renewal?");
    await waitFor(() => expect(fu.calls).toHaveLength(1));
    if (items.length > 0) {
      await act(async () => fu.calls[0]!.answer(items));
      await waitFor(() => expect(followUpsGroup()).not.toBeNull());
    }
    return { user, core, fu, fetchImpl };
  }

  it("shows follow-ups under the latest answer after it completes, after its action row", async () => {
    await answeredOnce();
    const group = followUpsGroup()!;
    expect(within(group).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "What does it cover?",
      "When is it due?",
    ]);
    const article = screen.getByLabelText(/assistant message/i);
    expect(article).toContainElement(group);
    const more = within(article).getByRole("button", { name: /more actions/i });
    expect(more.compareDocumentPosition(group) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("the request carries the answer's model, its question and its answer", async () => {
    const { fu } = await answeredOnce({}, []);
    expect(fu.calls[0]!.body).toEqual({ model: "m", question: "When is the renewal?", answer: "ok" });
  });

  it("older answers show none: after a second turn only the newest answer has the block", async () => {
    const { user, fu } = await answeredOnce();
    await sendText(user, "And the price?");
    await waitFor(() => expect(fu.calls).toHaveLength(2));
    await act(async () => fu.calls[1]!.answer(["Can I pay monthly?"]));
    await waitFor(() => expect(screen.getAllByRole("group", { name: "Suggested follow-ups" })).toHaveLength(1));
    const answers = screen.getAllByLabelText(/assistant message/i);
    expect(answers.at(-1)).toContainElement(followUpsGroup());
    expect(within(followUpsGroup()!).getByRole("button", { name: "Can I pay monthly?" })).toBeInTheDocument();
  });

  it("LUM-1198: no request after Core's own answer about a shared list", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["Added “milk” to Shopping list."], streamModel: "Lumogis", model: "Lumogis" };
    const { client, fetchImpl } = buildClientWithSpy({ core });
    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "put milk on the shopping list");
    await waitFor(() => expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent("Added"));
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    expect(fetchImpl.mock.calls.some(([u]) => String(u).endsWith("/chat/followups"))).toBe(false);
  });

  it("switch off: no request and no block", async () => {
    localStorage.setItem("lumogis-followups-hidden", "1");
    const user = userEvent.setup();
    const { client, fetchImpl } = buildClientWithSpy({ core: new FakeChatCore() });
    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Hi");
    await waitFor(() => expect(screen.getByLabelText(/assistant message/i)).toHaveTextContent("ok"));
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    expect(fetchImpl.mock.calls.some(([u]) => String(u).endsWith("/chat/followups"))).toBe(false);
    expect(followUpsGroup()).toBeNull();
  });

  it.each([
    ["cut off", { chunks: ["part of an ans"], finish: "length" as const }],
    ["empty", { chunks: [] }],
  ])("no request for a %s answer", async (_name, answer) => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = answer;
    const { client, fetchImpl } = buildClientWithSpy({ core });
    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Hi");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole("button", { name: /stop/i })).not.toBeInTheDocument());
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    expect(fetchImpl.mock.calls.some(([u]) => String(u).endsWith("/chat/followups"))).toBe(false);
  });

  it("no request for a stopped answer or one whose stream broke", async () => {
    for (const mode of ["hold", "cut"] as const) {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.answer = { chunks: ["partial-"], mode };
      const { client, fetchImpl } = buildClientWithSpy({ core });
      const view = renderChat(client);
      await waitFor(() => screen.getByLabelText(/model$/i));
      await sendText(user, "Hi");
      if (mode === "hold") await user.click(await screen.findByRole("button", { name: /stop/i }));
      await waitFor(() => expect(screen.queryByRole("button", { name: /stop/i })).not.toBeInTheDocument());
      await act(async () => new Promise((r) => setTimeout(r, 80)));
      expect(fetchImpl.mock.calls.some(([u]) => String(u).endsWith("/chat/followups"))).toBe(false);
      view.unmount();
    }
  });

  it("no request when a saved chat is opened from history", async () => {
    const core = new FakeChatCore();
    // The saved answer names its model, so only "it was not seen streaming here" stops a request.
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "First question"),
        savedMessage(2, "assistant", "First answer", { model: "claude" }),
        savedMessage(3, "user", "Second question"),
        savedMessage(4, "assistant", "Second answer", { model: "claude" }),
      ],
    });
    const { client, fetchImpl } = buildClientWithSpy({ core });
    renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Second answer");
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    expect(fetchImpl.mock.calls.some(([u]) => String(u).endsWith("/chat/followups"))).toBe(false);
    expect(followUpsGroup()).toBeNull();
  });

  it("a failed request shows nothing and no error text", async () => {
    const user = userEvent.setup();
    let called = 0;
    const { client } = buildClientWithSpy({
      core: new FakeChatCore(),
      followups: () => {
        called += 1;
        return jsonResponse(500, { detail: "boom" });
      },
    });
    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Hi");
    await waitFor(() => expect(called).toBe(1));
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    expect(followUpsGroup()).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/boom|went wrong|could not/i)).toBeNull();
  });

  it("a one-chunk SSE body on a new chat still asks once, and the navigation to /chat/<id> does not abort it", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    const fu = pendingFollowUps();
    const { client } = buildClientWithSpy({
      core,
      followups: fu.handler,
      // Core's real stream, delivered as ONE chunk (what route.fulfill does in Playwright).
      chat: async (init) => {
        const res = await core.handle(new URL("http://x/api/v1/chat/completions"), init)!;
        return sseResponse(sseStreamFrom([await res.text()]));
      },
    });
    renderChat(client);
    await waitFor(() => screen.getByLabelText(/model$/i));
    expect(here()).toBe("/chat");
    await sendText(user, "First question");
    await waitFor(() => expect(fu.calls).toHaveLength(1));
    await waitFor(() => expect(here()).toMatch(/^\/chat\/[0-9a-f-]{36}$/));
    expect(fu.calls[0]!.signal?.aborted).toBe(false);
    await act(async () => fu.calls[0]!.answer(["Next one?"]));
    expect(await screen.findByRole("group", { name: "Suggested follow-ups" })).toBeInTheDocument();
    expect(fu.calls).toHaveLength(1);
  });

  it("no second request when the saved row replaces the in-flight turn", async () => {
    const { core, fu } = await answeredOnce();
    // The refetch after the turn swaps the in-flight turn for the saved rows.
    await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(0));
    await act(async () => new Promise((r) => setTimeout(r, 100)));
    expect(fu.calls).toHaveLength(1);
    expect(followUpsGroup()).not.toBeNull();
  });

  it("typing in the composer aborts the in-flight request; focus alone does not", async () => {
    const { user, fu } = await answeredOnce({}, []);
    const composer = screen.getByLabelText(/^message$/i);
    await user.click(composer);
    expect(fu.calls[0]!.signal?.aborted).toBe(false);
    await user.type(composer, "a");
    expect(fu.calls[0]!.signal?.aborted).toBe(true);
  });

  it("typing keeps suggestions that are already shown", async () => {
    const { user } = await answeredOnce();
    await user.type(screen.getByLabelText(/^message$/i), "draft");
    expect(followUpsGroup()).not.toBeNull();
  });

  describe("abort triggers on a saved chat", () => {
    async function pendingOnSavedChat(core: FakeChatCore) {
      const user = userEvent.setup();
      const fu = pendingFollowUps();
      renderChat(buildClient({ core, followups: fu.handler }), undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Second answer");
      await sendText(user, "Third question");
      await waitFor(() => expect(fu.calls).toHaveLength(1));
      expect(fu.calls[0]!.signal?.aborted).toBe(false);
      return { user, fu };
    }

    it("Regenerate", async () => {
      const core = new FakeChatCore();
      twoTurnChat(core);
      const { user, fu } = await pendingOnSavedChat(core);
      await waitFor(() => expect(screen.queryByRole("button", { name: "Regenerate" })).not.toBeNull());
      await user.click(screen.getAllByRole("button", { name: "Regenerate" }).at(-1)!);
      await waitFor(() => expect(fu.calls[0]!.signal?.aborted).toBe(true));
      expect(followUpsGroup()).toBeNull();
    });

    it("Edit", async () => {
      const core = new FakeChatCore();
      twoTurnChat(core);
      const { user, fu } = await pendingOnSavedChat(core);
      await waitFor(() => expect(screen.queryAllByRole("button", { name: "Edit" }).length).toBeGreaterThan(0));
      await user.click(screen.getAllByRole("button", { name: "Edit" }).at(-1)!);
      await waitFor(() => expect(fu.calls[0]!.signal?.aborted).toBe(true));
    });

    it("a version switch", async () => {
      const core = new VersionedCore();
      editedChat(core);
      const user = userEvent.setup();
      const fu = pendingFollowUps();
      renderChat(buildClient({ core, followups: fu.handler }), undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Answer to the edit");
      await sendText(user, "Third question");
      await waitFor(() => expect(fu.calls).toHaveLength(1));
      await user.click(await screen.findByRole("button", { name: "Previous version" }));
      await waitFor(() => expect(fu.calls[0]!.signal?.aborted).toBe(true));
    });

    it("another chat in the list", async () => {
      const core = new FakeChatCore();
      twoTurnChat(core);
      core.addChat(OTHER_ID, { title: "Garden", messages: [savedMessage(1, "user", "Garden Q"), savedMessage(2, "assistant", "Garden A")] });
      const { user, fu } = await pendingOnSavedChat(core);
      await user.click(await screen.findByRole("button", { name: /^Garden/ }));
      await waitFor(() => expect(here()).toBe(`/chat/${OTHER_ID}`));
      expect(fu.calls[0]!.signal?.aborted).toBe(true);
    });

    it("New chat", async () => {
      const core = new FakeChatCore();
      twoTurnChat(core);
      const { user, fu } = await pendingOnSavedChat(core);
      await user.click(screen.getByRole("button", { name: /^New chat$/i }));
      await waitFor(() => expect(here()).toBe("/chat"));
      expect(fu.calls[0]!.signal?.aborted).toBe(true);
    });
  });

  it("a tap sends the suggestion as the next question and keeps the draft", async () => {
    const { user, core } = await answeredOnce();
    await user.type(screen.getByLabelText(/^message$/i), "draft");
    await user.click(screen.getByRole("button", { name: "What does it cover?" }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    const wire = core.chatBodies[1]!.messages as Array<{ role: string; content: string }>;
    expect(wire.at(-1)).toEqual({ role: "user", content: "What does it cover?" });
    expect((screen.getByLabelText(/^message$/i) as HTMLTextAreaElement).value).toBe("draft");
    await waitFor(() => expect(screen.getAllByLabelText(/assistant message/i)).toHaveLength(2));
    expect(screen.getAllByLabelText(/assistant message/i)[0]).not.toContainElement(followUpsGroup());
  });

  // LUM-1047 fix pass 2: press and hold a suggestion to put it in the box (the message
  // long-press pattern: fake timers that still advance, then the release; the click after it
  // lands on the transcript because the group is gone).
  describe("hold to edit", () => {
    afterEach(() => vi.useRealTimers());
    const composer = () => screen.getByLabelText(/^message$/i) as HTMLTextAreaElement;
    async function hold(name: string, pointerType: "touch" | "mouse") {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const btn = screen.getByRole("button", { name });
      fireEvent.pointerDown(btn, { pointerType, button: 0 });
      await act(async () => {
        vi.advanceTimersByTime(550);
      });
      fireEvent.pointerUp(btn, { pointerType, button: 0 });
      if (pointerType === "touch") fireEvent.touchEnd(btn);
      else fireEvent.click(btn);
      fireEvent.click(screen.getByRole("region", { name: /conversation transcript/i }));
    }

    it("a hold puts the suggestion after the draft on a new line, sends nothing and clears the suggestions", async () => {
      const { user, core } = await answeredOnce();
      await user.type(composer(), "my draft");
      act(() => composer().blur()); // a phone: the hold must not bring the keyboard back
      await hold("When is it due?", "touch");
      expect(composer().value).toBe("my draft\nWhen is it due?");
      expect(core.chatBodies).toHaveLength(1);
      expect(followUpsGroup()).toBeNull();
      expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
      expect(document.activeElement).not.toBe(composer());
      await act(async () => new Promise((r) => setTimeout(r, 50)));
      expect(core.chatBodies).toHaveLength(1);
    });

    it("on an empty box the suggestion alone goes in", async () => {
      await answeredOnce();
      await hold("What does it cover?", "touch");
      expect(composer().value).toBe("What does it cover?");
    });

    it("a mouse hold also focuses the box with the caret at the end", async () => {
      const { core } = await answeredOnce();
      await hold("When is it due?", "mouse");
      expect(composer().value).toBe("When is it due?");
      await waitFor(() => expect(document.activeElement).toBe(composer()));
      expect(composer().selectionStart).toBe("When is it due?".length);
      expect(core.chatBodies).toHaveLength(1);
    });
  });

  it("keyboard activation moves focus to the composer; a click (also detail 0) does not", async () => {
    const { core } = await answeredOnce();
    const composer = screen.getByLabelText(/^message$/i);
    const btn = screen.getByRole("button", { name: "What does it cover?" });
    btn.focus();
    fireEvent.click(btn, { detail: 0 });
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect(document.activeElement).not.toBe(composer);
  });

  it("keyboard Enter on a suggestion sends it and moves focus to the composer", async () => {
    const { core } = await answeredOnce();
    const btn = screen.getByRole("button", { name: "When is it due?" });
    btn.focus();
    fireEvent.keyDown(btn, { key: "Enter" });
    fireEvent.click(btn);
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect(document.activeElement).toBe(screen.getByLabelText(/^message$/i));
  });

  it("no request after a Continue turn", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: ["part of an ans"], finish: "length" };
    const fu = pendingFollowUps();
    renderChat(buildClient({ core, followups: fu.handler }));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await sendText(user, "Tell me a lot");
    await screen.findByTestId("cut-off-badge");
    core.answer = { chunks: [" ...and the rest"] };
    // The chat's address can land one render after the badge (see the Continue test at the top of this block).
    await user.click(await screen.findByRole("button", { name: "Continue" }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    await waitFor(() => expect(screen.queryByRole("button", { name: /stop/i })).not.toBeInTheDocument());
    await act(async () => new Promise((r) => setTimeout(r, 80)));
    expect(fu.calls).toHaveLength(0);
  });

  it("offline: the block is gone", async () => {
    await answeredOnce();
    await act(async () => {
      Object.defineProperty(navigator, "onLine", { value: false, writable: true, configurable: true });
      window.dispatchEvent(new Event("offline"));
    });
    try {
      await waitFor(() => expect(followUpsGroup()).toBeNull());
    } finally {
      await act(async () => {
        Object.defineProperty(navigator, "onLine", { value: true, writable: true, configurable: true });
        window.dispatchEvent(new Event("online"));
      });
    }
  });

  it("a temporary chat shows follow-ups too", async () => {
    const user = userEvent.setup();
    const fu = pendingFollowUps();
    const { client } = buildClientWithSpy({
      followups: fu.handler,
      chat: () => sseResponse(sseStreamFrom([sseChunk("Temp answer"), sseChunk("", "stop"), "data: [DONE]\n\n"])),
    });
    renderChat(client, undefined, { path: "/chat/temporary" });
    await screen.findByTestId("temporary-chat-banner");
    await sendText(user, "Temp question");
    await waitFor(() => expect(fu.calls).toHaveLength(1));
    expect(fu.calls[0]!.body).toEqual({ model: "claude", question: "Temp question", answer: "Temp answer" });
    await act(async () => fu.calls[0]!.answer(["Temp next?"]));
    expect(await screen.findByRole("button", { name: "Temp next?" })).toBeInTheDocument();
  });

  // The readOnly guard itself is unreachable (a read-only chat cannot stream); this pins the
  // visible outcome for a reopened shared chat only.
  it("a reopened read-only shared chat shows none and asks for none", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      readOnly: true,
      messages: [savedMessage(1, "user", "Shared Q"), savedMessage(2, "assistant", "Shared A")],
    });
    const { client, fetchImpl } = buildClientWithSpy({ core });
    renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Shared A");
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    expect(followUpsGroup()).toBeNull();
    expect(fetchImpl.mock.calls.some(([u]) => String(u).endsWith("/chat/followups"))).toBe(false);
  });
});


describe("ChatPage — the weekly online line (LUM-1038, D10)", () => {
  const ONLINE = () =>
    jsonResponse(200, {
      week: 1,
      week_start: "2026-12-06T23:00:00Z",
      week_end: "2026-12-13T23:00:00Z",
      timezone: "Europe/Berlin",
      timezone_source: "saved",
      online_questions: 2,
      local_questions: 3,
      by_model: [{ model: "claude", questions: 2 }],
      kinds: [],
      chats: [],
      more_chats: 0,
      other_online: 0,
      recorded_since: null,
      lookup_models: [],
      connected_app_last_used_at: null,
      background_online: [],
      checks_failed: [],
    });

  beforeEach(() => {
    stubEventStreams();
    globalThis.localStorage.removeItem("lumogis:online-week-seen");
  });

  it("shows on the start screen of an empty chat", async () => {
    renderChat(buildClient({ online: ONLINE }));
    const line = await screen.findByTestId("weekly-online-line");
    expect(line).toHaveTextContent("Last week 2 of your questions went to Claude (online).");
  });

  it("also shows when /chat reopens a chat that has messages", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { model: "claude", messages: [savedMessage(1, "user", "Q"), savedMessage(2, "assistant", "A")] });
    renderChat(buildClient({ core, online: ONLINE }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("A");
    expect(await screen.findByTestId("weekly-online-line")).toBeInTheDocument();
  });

  it("never shows in a temporary chat that has messages, and asks nothing there", async () => {
    const { client, fetchImpl } = buildClientWithSpy({ online: ONLINE });
    const user = userEvent.setup();
    renderChat(client, undefined, { path: "/chat/temporary" });
    await screen.findByLabelText(/^message$/i);
    await sendText(user, "a question");
    await screen.findByText("ok");
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByTestId("weekly-online-line")).toBeNull();
    expect(fetchImpl.mock.calls.some(([u]) => String(u).includes("/api/v1/me/online-activity"))).toBe(false);
  });

  it("never shows in an empty temporary chat, and asks nothing there", async () => {
    const { client, fetchImpl } = buildClientWithSpy({ online: ONLINE });
    renderChat(client, undefined, { path: "/chat/temporary" });
    await screen.findByLabelText(/^message$/i);
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByTestId("weekly-online-line")).toBeNull();
    expect(fetchImpl.mock.calls.some(([u]) => String(u).includes("/api/v1/me/online-activity"))).toBe(false);
  });
});

// LUM-1049: a search result opens its chat at the matching message; `/chat?search=` opens the
// list's search. The search itself is Core's (pytest) and the result list has its own tests.
describe("ChatPage chat search (LUM-1049)", () => {
  const mid = (seq: number): string => `00000000-0000-4000-8000-${String(seq).padStart(12, "0")}`;
  let scrolled: Element[];

  beforeEach(async () => {
    // Let the previous test's second-frame scroll fire before this one starts counting.
    await new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));
    scrolled = [];
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this);
    };
  });
  afterEach(() => {
    // @ts-expect-error the stub is removed again
    delete Element.prototype.scrollIntoView;
    setLastOpenConversationId(null);
  });

  function twoTurnChat(): FakeChatCore {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      model: "claude",
      messages: [savedMessage(1, "user", "Q one"), savedMessage(2, "assistant", "A one"), savedMessage(3, "user", "Q two"), savedMessage(4, "assistant", "A two")],
    });
    return core;
  }

  it("W10 every saved bubble carries its id; ?m= scrolls to the match, marks it, and leaves the URL", async () => {
    renderChat(buildClient({ core: twoTurnChat() }), undefined, { path: `/chat/${CHAT_ID}?m=${mid(2)}` });
    await screen.findByText("A one");
    await waitFor(() => expect(scrolled.length).toBeGreaterThan(0));
    const ids = Array.from(document.querySelectorAll("[data-message-id]")).map((e) => e.getAttribute("data-message-id"));
    expect(ids).toEqual([mid(1), mid(2), mid(3), mid(4)]);
    expect(scrolled[0]!.getAttribute("data-message-id")).toBe(mid(2));
    expect(document.querySelector('[data-found="true"]')?.getAttribute("data-message-id")).toBe(mid(2));
    await waitFor(() => expect(here()).toBe(`/chat/${CHAT_ID}`));
  });

  it("W10 a match that is not on the shown path says so and offers Show that version", async () => {
    renderChat(buildClient({ core: twoTurnChat() }), undefined, { path: `/chat/${CHAT_ID}?m=${mid(9)}` });
    await screen.findByText("A one");
    const line = await screen.findByTestId("other-version-line");
    expect(line).toHaveTextContent("The match is in another version of this message.");
    expect(within(line).getByRole("button", { name: "Show that version" })).toBeInTheDocument();
    expect(here()).toContain("m="); // stays until the version is shown
    // The line itself is brought into view; no message is scrolled to.
    expect(scrolled.filter((e) => e.hasAttribute("data-message-id"))).toHaveLength(0);
    expect(scrolled).toContain(line);
  });

  it("W11 /chat?search= with no last open chat stays on /chat, opens the list search filled, and drops the param", async () => {
    renderChat(buildClient({ core: new FakeChatCore() }), undefined, { path: "/chat?search=roof" });
    const field = await screen.findByRole("searchbox", { name: "Words to find in your chats" });
    expect(field).toHaveValue("roof");
    await waitFor(() => expect(here()).toBe("/chat"));
  });

  it("W11 with a last open chat it lands on that chat, the search open", async () => {
    setLastOpenConversationId(CHAT_ID);
    renderChat(buildClient({ core: twoTurnChat() }), undefined, { path: "/chat?search=roof" });
    expect(await screen.findByRole("searchbox", { name: "Words to find in your chats" })).toHaveValue("roof");
    await waitFor(() => expect(here()).toBe(`/chat/${CHAT_ID}`));
  });

  it("W9 choosing a result in another chat opens that chat at the message; the search stays open", async () => {
    const OTHER_ID = "22222222-2222-4222-8222-222222222222";
    const core = twoTurnChat();
    core.addChat(OTHER_ID, { title: "Roof quote", messages: [savedMessage(1, "user", "Q"), savedMessage(2, "assistant", "the roofer said")] });
    const search = (): Response =>
      jsonResponse(200, {
        results: [
          {
            conversation_id: OTHER_ID, title: "Roof quote", summary: "", ended_at: CORE_NOW_ISO, scope: "personal",
            is_owner: true, share_status: "personal",
            match: { field: "message", message_id: mid(2), role: "assistant", snippet: "the roofer said", highlights: [], in_other_version: false },
          },
        ],
        next_cursor: null,
      });
    const user = userEvent.setup();
    renderChat(buildClient({ core, search }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("A one");
    await user.click(screen.getByRole("button", { name: "Search chats" }));
    await user.type(await screen.findByRole("searchbox", { name: "Words to find in your chats" }), "roofer");
    await user.click(await screen.findByRole("button", { name: /Roof quote/ }));
    await waitFor(() => expect(here()).toMatch(new RegExp(`^/chat/${OTHER_ID}`)));
    expect(screen.getByRole("searchbox", { name: "Words to find in your chats" })).toHaveValue("roofer");
    expect(await within(screen.getByLabelText(/conversation transcript/i)).findByText("the roofer said")).toBeInTheDocument();
  });
});

// LUM-1040: a new chat started in a project carries the project's id on its first turn only.
describe("ChatPage — projects (LUM-1040)", () => {
  const PROJECT_ID = "99999999-9999-4999-8999-999999999999";
  const project = {
    project_id: PROJECT_ID,
    name: "Bathroom",
    instructions: "",
    scope: "personal",
    is_owner: true,
    chat_count: 0,
    file_count: 0,
    created_at: CORE_NOW_ISO,
    updated_at: CORE_NOW_ISO,
  };
  const withChat = (): FakeChatCore => {
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { title: "Roof", messages: [savedMessage(1, "user", "Roof Q"), savedMessage(2, "assistant", "Roof A")] });
    return core;
  };

  it("New chat in this project stays on a new chat (no redirect) and the first send carries project_id, later sends do not", async () => {
    const user = userEvent.setup();
    setLastOpenConversationId(CHAT_ID);
    const core = withChat();
    renderChat(buildClient({ core, projects: [project] }), undefined, {
      state: { newChat: true, projectId: PROJECT_ID },
    });
    await screen.findByTestId("chat-home");
    expect(here()).toBe("/chat");
    expect(await screen.findByTestId("chat-project-label")).toHaveTextContent("Bathroom");

    await sendText(user, "First question");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.project_id).toBe(PROJECT_ID);

    // The chat now has an id: the header comes from the saved chat and the next turn sends none.
    await waitFor(() => expect(here()).toMatch(/^\/chat\/[0-9a-f-]{36}$/));
    await sendText(user, "Second question");
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect(core.chatBodies[1]!.project_id).toBeUndefined();
  });

  // VERIFY-PLAN: the plan's "Continue in a new chat from a project chat" case, which had no test.
  it("a new chat started with a summary of a project chat stays in the project", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      title: "Roof",
      projectId: PROJECT_ID,
      messages: [savedMessage(1, "user", "Roof Q"), savedMessage(2, "assistant", "Roof A")],
    });
    core.answer = { chunks: ["more"], context: { history_dropped: 3, history_share: 1.4 } };
    core.summariseStatus = "up_to_date";
    core.continueSeed = [{ role: "user", content: "[Prior conversation context]\nSummary: two roof quotes" }];
    renderChat(buildClient({ core, projects: [project] }), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Roof A");
    await sendText(user, "Another question");
    const notice = await screen.findByTestId("long-chat-notice");
    expect(core.chatBodies[0]!.project_id).toBeUndefined(); // a saved chat keeps its own project

    await user.click(within(notice).getByRole("button", { name: "Start a new chat with a summary" }));
    await waitFor(() => expect(here()).toBe("/chat"));
    expect(await screen.findByTestId("chat-project-label")).toHaveTextContent("Bathroom");
    core.answer = { chunks: ["fresh"] };
    await sendText(user, "What now?");
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect(core.chatBodies[1]!.conversation_id).not.toBe(CHAT_ID);
    expect(core.chatBodies[1]!.project_id).toBe(PROJECT_ID);
  });

  it("a first send that fails and is retried still carries project_id", async () => {
    const user = userEvent.setup();
    const bodies: Array<Record<string, unknown>> = [];
    const chat = (init?: RequestInit): Response => {
      bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      if (bodies.length === 1) return jsonResponse(503, { detail: { error: "llm_provider_unavailable" } });
      return sseResponse(sseStreamFrom([sseChunk("ok", "stop"), "data: [DONE]\n\n"]));
    };
    renderChat(buildClient({ chat, projects: [project] }), undefined, {
      state: { newChat: true, projectId: PROJECT_ID },
    });
    await screen.findByTestId("chat-home");
    await sendText(user, "Hello");
    await waitFor(() => expect(bodies).toHaveLength(1));
    await user.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[0]!.project_id).toBe(PROJECT_ID);
    expect(bodies[1]!.project_id).toBe(PROJECT_ID);
  });

  it("a plain New chat sends no project_id", async () => {
    const user = userEvent.setup();
    const core = withChat();
    renderChat(buildClient({ core, projects: [project] }), undefined, { state: { newChat: true } });
    await screen.findByTestId("chat-home");
    expect(screen.queryByTestId("chat-project-label")).toBeNull();
    await sendText(user, "Hello");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.project_id).toBeUndefined();
  });

  it("the header shows no label, and no id, when the projects list does not hold the project", async () => {
    const core = withChat();
    renderChat(buildClient({ core, projects: [] }), undefined, {
      state: { newChat: true, projectId: PROJECT_ID },
    });
    await screen.findByTestId("chat-home");
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId("chat-project-label")).toBeNull();
    expect(screen.queryByText(PROJECT_ID)).toBeNull();
  });

  it("a project chat's Library pick (the attach effect rewrites the router state) still sends project_id", async () => {
    const user = userEvent.setup();
    const core = withChat();
    renderChat(buildClient({ core, projects: [project] }), undefined, {
      state: { newChat: true, projectId: PROJECT_ID, prefill: "About the quote" },
    });
    await waitFor(() => expect((screen.getByLabelText(/^message$/i) as HTMLTextAreaElement).value).toBe("About the quote"));
    // The prefill effect replaced the router state; the project travelled with it.
    await waitFor(() => expect(hereState()).toEqual({ newChat: true, projectId: PROJECT_ID }));
    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.project_id).toBe(PROJECT_ID);
  });
});

// ── camera pictures under an answer ───────────────────────────────────────────

describe("ChatPage — camera pictures", () => {
  const caption = "02:14 Front door camera: person (porch)";
  const door = { event_id: "1766455200.000000-per03c", caption, person: true, at: 1766455200 };
  const step = { kind: "tool" as const, label: "Read what happened at home", ran: true, pictures: [door] };
  const local = { path: "local" as const, auto: true, model: "ollama-mistral", reasons: [], kept_local_sent: false };

  // The picture itself is CameraPictures' test; here a refusal is enough to see it was mounted.
  const withPictures = (cfg: RouterCfg = {}): ApiClient => {
    const { client, fetchImpl } = buildClientWithSpy(cfg);
    const scripted = fetchImpl.getMockImplementation()!;
    fetchImpl.mockImplementation(async (input, init) =>
      String(input).includes("/house/camera-events/") ? jsonResponse(404, { detail: { code: "picture_gone" } }) : scripted(input, init),
    );
    return client;
  };
  const shown = () => screen.queryByText("This picture is no longer available.");
  const noTrace = (messages: unknown) => {
    for (const m of messages as object[]) expect(Object.keys(m).sort()).toEqual(["content", "role"]);
    expect(JSON.stringify(messages)).not.toContain(door.event_id);
  };

  it("nothing while the answer streams, then the camera under it", async () => {
    const user = userEvent.setup();
    const encoder = new TextEncoder();
    let ctl!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({ start: (c) => void (ctl = c) });
    const push = (part: string) => ctl.enqueue(encoder.encode(part));
    renderChat(withPictures({ chat: () => sseResponse(body) }), undefined, { path: "/chat/temporary" });
    await screen.findByTestId("temporary-chat-banner");
    await sendText(user, "Who came to the door?");
    act(() => {
      push(`data: ${JSON.stringify({ choices: [{ index: 0, delta: {}, finish_reason: null }], lumogis: { route: local, step } })}\n\n`);
      push(sseChunk("Someone did."));
    });
    await screen.findByText("Someone did.");
    expect(screen.queryByTestId("camera-pictures")).toBeNull();
    act(() => {
      push(sseChunk("", "stop"));
      push("data: [DONE]\n\n");
      ctl.close();
    });
    expect(await screen.findByTestId("camera-pictures")).toBeInTheDocument();
    await waitFor(() => expect(shown()).toBeInTheDocument());
  });

  it("a reopened chat shows them, and the next question sends none of them", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, {
      messages: [
        savedMessage(1, "user", "Who came to the door?"),
        savedMessage(2, "assistant", "Someone did.", { steps: [step], route: local }),
      ],
    });
    renderChat(withPictures({ core }), undefined, { path: `/chat/${CHAT_ID}` });
    await waitFor(() => expect(shown()).toBeInTheDocument());
    await sendText(user, "And the car?");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    noTrace(core.chatBodies[0]!.messages);
  });

  it("a temporary chat shows them, and its next question sends none of them", async () => {
    const user = userEvent.setup();
    const bodies: Array<Record<string, unknown>> = [];
    const answer = (): Response =>
      sseResponse(
        sseStreamFrom([
          `data: ${JSON.stringify({ choices: [{ index: 0, delta: {}, finish_reason: null }], lumogis: { route: local, step } })}\n\n`,
          sseChunk("Someone did.", "stop"),
          "data: [DONE]\n\n",
        ]),
      );
    renderChat(
      withPictures({
        chat: (init) => {
          bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
          return answer();
        },
      }),
      undefined,
      { path: "/chat/temporary" },
    );
    await screen.findByTestId("temporary-chat-banner");
    await sendText(user, "Who came to the door?");
    await waitFor(() => expect(shown()).toBeInTheDocument());
    await sendText(user, "And the car?");
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1]!.messages).toHaveLength(3);
    noTrace(bodies[1]!.messages);
  });
});

describe("ChatPage — stopped before Core named the turn (LUM-1191)", () => {
  const CHAT_URL = new URL("/api/v1/chat/completions", "http://x");

  /** Core saves the turn (unless `saves` is false), but nothing reaches the page. */
  function silent(core: FakeChatCore, init: RequestInit | undefined, saves = true): Promise<Response> {
    if (saves) void core.handle(CHAT_URL, init);
    return new Promise((_, reject) =>
      init!.signal!.addEventListener("abort", () => {
        const err = new Error("aborted");
        err.name = "AbortError";
        reject(err);
      }),
    );
  }

  /** The first send is `first`; every later one is Core's ordinary answer. */
  function clientWithFirstSend(core: FakeChatCore, first: (init?: RequestInit) => Response | Promise<Response>) {
    let sends = 0;
    return buildClient({
      core,
      chat: (init) => (++sends === 1 ? first(init) : (core.handle(CHAT_URL, init) as Response)),
    });
  }

  /** Hold back reads of a chat until `release` is called. */
  function gateDetail(core: FakeChatCore): { close(): void; release(): void } {
    const handle = core.handle.bind(core);
    let gate: Promise<void> | null = null;
    let open = (): void => undefined;
    vi.spyOn(core, "handle").mockImplementation((url, init) => {
      const read = (init?.method ?? "GET") === "GET" && url.pathname.startsWith("/api/v1/conversations/");
      if (!read || gate === null) return handle(url, init);
      return gate.then(() => handle(url, init) as Response);
    });
    return {
      close: () => {
        gate = new Promise<void>((resolve) => (open = resolve));
      },
      release: () => {
        gate = null;
        open();
      },
    };
  }

  const questions = (): string[] => screen.queryAllByLabelText(/user message/i).map((b) => b.textContent ?? "");
  const answers = (): HTMLElement[] => screen.queryAllByLabelText(/assistant message/i);
  const box = (): HTMLTextAreaElement => screen.getByLabelText(/^message$/i) as HTMLTextAreaElement;

  async function stopFirst(user: ReturnType<typeof userEvent.setup>, text: string): Promise<void> {
    await sendText(user, text);
    await user.click(await screen.findByRole("button", { name: /stop/i }));
    await waitFor(() => expect(screen.queryByRole("button", { name: /stop/i })).not.toBeInTheDocument());
  }

  function expectOrder(...texts: string[]): void {
    expect(questions()).toHaveLength(texts.length);
    texts.forEach((t, i) => expect(questions()[i]).toContain(t));
  }

  it("in a new chat the first question stays when the second is sent, before and after the read-back", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: [], mode: "hold" };
    const gate = gateDetail(core);
    renderChat(clientWithFirstSend(core, (init) => silent(core, init)));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await stopFirst(user, "First question");
    const chatId = [...core.chats.keys()][0]!;
    core.finalize(chatId, "stopped", "");

    core.answer = { chunks: ["second answer"] };
    gate.close();
    await sendText(user, "Second question");
    await screen.findByText("second answer");
    expectOrder("First question", "Second question");

    gate.release();
    // Both are read back: the page now shows Core's rows, each once.
    await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(0));
    await waitFor(() => expect(answers()).toHaveLength(2));
    expectOrder("First question", "Second question");
    expect(answers()[0]).toHaveTextContent("Stopped");
    expect(answers()[1]).toHaveTextContent("second answer");
  });

  it("in a saved chat there is one question and one Stopped answer below it", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Old Q"), savedMessage(2, "assistant", "Old A")] });
    core.answer = { chunks: [], mode: "hold" };
    renderChat(clientWithFirstSend(core, (init) => silent(core, init)), undefined, { path: `/chat/${CHAT_ID}` });
    await screen.findByText("Old A");
    const gets = core.detailGets.length;
    await stopFirst(user, "Stopped question");

    await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(gets));
    await waitFor(() => expect(answers()).toHaveLength(2));
    core.finalize(CHAT_ID, "stopped", "");
    await new Promise((r) => setTimeout(r, 50));
    expectOrder("Old Q", "Stopped question");
    expect(answers()).toHaveLength(2);
    expect(answers()[1]).toHaveTextContent("Stopped");
    const rows = screen.getAllByLabelText(/(user|assistant) message/i);
    expect(rows[2]).toHaveTextContent("Stopped question");
    expect(rows[3]).toBe(answers()[1]);
  });

  it("a question Core never saved stays after the second is sent, and goes once the second is read back", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    const gate = gateDetail(core);
    renderChat(clientWithFirstSend(core, (init) => silent(core, init, false)));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await stopFirst(user, "Lost question");

    core.answer = { chunks: ["second answer"] };
    gate.close();
    await sendText(user, "Second question");
    await screen.findByText("second answer");
    expectOrder("Lost question", "Second question");

    gate.release();
    await waitFor(() => expectOrder("Second question"));
  });

  it("the order stays while Core still writes the first answer and the second is done", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = { chunks: [], mode: "hold" };
    renderChat(clientWithFirstSend(core, (init) => silent(core, init)));
    await waitFor(() => screen.getByLabelText(/model$/i));
    await stopFirst(user, "First question");
    const chatId = [...core.chats.keys()][0]!;

    core.answer = { chunks: ["second answer"] };
    await sendText(user, "Second question");
    await screen.findByText("second answer");
    await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(0));
    await new Promise((r) => setTimeout(r, 50));
    expectOrder("First question", "Second question");

    core.finalize(chatId, "stopped", "kept by Core");
    // Core's last answer is finished, so nothing polls; coming back to the window reads again.
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await screen.findByText("kept by Core");
    focusManager.setFocused(undefined);
    expectOrder("First question", "Second question");
    expect(answers()[1]).toHaveTextContent("second answer");
  });

  it("a question that looked unsent but Core saved shows once, with its answer, and is not kept as a draft", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Old Q"), savedMessage(2, "assistant", "Old A")] });
    core.answer = { chunks: [], mode: "hold" };
    renderChat(
      clientWithFirstSend(core, async (init) => {
        void core.handle(CHAT_URL, init);
        core.finalize(CHAT_ID, "complete", "Saved answer");
        throw new TypeError("Failed to fetch");
      }),
      undefined,
      { path: `/chat/${CHAT_ID}` },
    );
    await screen.findByText("Old A");

    await sendText(user, "Did it arrive?");

    await screen.findByText("Saved answer");
    await waitFor(() => expectOrder("Old Q", "Did it arrive?"));
    expect(screen.queryByText(/not sent/i)).not.toBeInTheDocument();
    expect(box().value).toBe("");
    await waitFor(async () => expect(await drafts.getDraft(drafts.makeChatDraftKey(CHAT_ID))).toBeUndefined());
  });

  it("an unsent question found saved is taken out of the box and the draft, when it was typed again", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Old Q"), savedMessage(2, "assistant", "Old A")] });
    core.answer = { chunks: [], mode: "hold" };
    const gate = gateDetail(core);
    renderChat(
      clientWithFirstSend(core, async (init) => {
        void core.handle(CHAT_URL, init);
        core.finalize(CHAT_ID, "complete", "Saved answer");
        gate.close();
        throw new TypeError("Failed to fetch");
      }),
      undefined,
      { path: `/chat/${CHAT_ID}` },
    );
    await screen.findByText("Old A");
    await sendText(user, "Did it arrive?");
    await screen.findByRole("alert");
    await user.type(box(), "Did it arrive?");

    gate.release();

    await screen.findByText("Saved answer");
    await waitFor(() => expect(box().value).toBe(""));
    expectOrder("Old Q", "Did it arrive?");
    // Longer than the wait before a typed draft is stored.
    await new Promise((r) => setTimeout(r, 500));
    expect(await drafts.getDraft(drafts.makeChatDraftKey(CHAT_ID))).toBeUndefined();
  });

  describe("Retry on a stopped question", () => {
    const OLD = [savedMessage(1, "user", "Old Q"), savedMessage(2, "assistant", "Old A")];

    /** The first send stops silently; the ids and bodies of every send are kept. */
    function stoppedSend(core: FakeChatCore, saves: boolean) {
      const bodies: Array<Record<string, unknown>> = [];
      const client = buildClient({
        core,
        chat: (init) => {
          bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
          return bodies.length === 1 ? silent(core, init, saves) : (core.handle(CHAT_URL, init) as Response);
        },
      });
      return { client, bodies };
    }
    const retry = async (user: ReturnType<typeof userEvent.setup>): Promise<void> => {
      await user.click(await screen.findByRole("button", { name: "Retry" }));
    };

    it("Core never saved it: it is sent again with the same id and nothing is replaced", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.addChat(CHAT_ID, { messages: [...OLD] });
      const { client, bodies } = stoppedSend(core, false);
      renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Old A");
      await stopFirst(user, "Lost question");

      core.answer = { chunks: ["at last"] };
      await retry(user);

      expect(await screen.findByText("at last", undefined, { timeout: 4000 })).toBeInTheDocument();
      expect(bodies).toHaveLength(2);
      expect(bodies[1]!.user_message_id).toBe(bodies[0]!.user_message_id);
      expect(bodies[1]!.replaces_message_id).toBeUndefined();
      expect(core.replaced).toEqual([]);
      expectOrder("Old Q", "Lost question");
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });

    it("a message sent while Retry still reads the chat leaves the stopped question there", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.addChat(CHAT_ID, { messages: [...OLD] });
      const { client, bodies } = stoppedSend(core, false);
      renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Old A");
      await stopFirst(user, "Lost question");

      core.answer = { chunks: [], mode: "hold" };
      await retry(user);
      await sendText(user, "Something else");
      await new Promise((r) => setTimeout(r, 1800));

      expect(bodies).toHaveLength(2);
      expectOrder("Old Q", "Lost question", "Something else");
    });

    it("works in a new chat", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      const { client, bodies } = stoppedSend(core, false);
      renderChat(client);
      await waitFor(() => screen.getByLabelText(/model$/i));
      await stopFirst(user, "Lost question");

      core.answer = { chunks: ["at last"] };
      await retry(user);

      expect(await screen.findByText("at last", undefined, { timeout: 4000 })).toBeInTheDocument();
      expect(bodies[1]!.user_message_id).toBe(bodies[0]!.user_message_id);
      expectOrder("Lost question");
      await waitFor(() => expect(here()).toBe(`/chat/${String(bodies[0]!.conversation_id)}`));
    });

    it("a new chat Core did save after all opens its address", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      const { client, bodies } = stoppedSend(core, true);
      renderChat(client);
      await waitFor(() => screen.getByLabelText(/model$/i));
      await stopFirst(user, "Saved question");
      const chatId = [...core.chats.keys()][0]!;
      core.finalize(chatId, "stopped", "kept by Core");

      // The chat can't be read just now, so the question goes again and Core says it has it.
      core.detailMode = { status: 500 };
      await retry(user);
      await waitFor(() => expect(bodies).toHaveLength(2), { timeout: 4000 });
      core.detailMode = "ok";

      await waitFor(() => expect(here()).toBe(`/chat/${chatId}`));
    });

    it("Core holds it: the saved question is asked again, as before", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.addChat(CHAT_ID, { messages: [...OLD] });
      const gate = gateDetail(core);
      const { client, bodies } = stoppedSend(core, true);
      renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Old A");
      gate.close();
      await stopFirst(user, "Saved question");
      core.finalize(CHAT_ID, "stopped", "");

      await retry(user);
      gate.release();

      await waitFor(() => expect(core.replaced).toEqual([bodies[0]!.user_message_id]));
      await screen.findByText("ok");
      expectOrder("Old Q", "Saved question");
    });

    it("Core holds it and its answer changed something: Retry asks first", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.addChat(CHAT_ID, { messages: [...OLD] });
      core.answer = { chunks: [], mode: "hold" };
      const gate = gateDetail(core);
      const { client } = stoppedSend(core, true);
      renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Old A");
      gate.close();
      await stopFirst(user, "Add milk to the list");
      core.finalize(CHAT_ID, "stopped", "");
      core.chats.get(CHAT_ID)!.messages.at(-1)!.steps = [
        { kind: "tool", label: "Added to the list", write: true, ran: true },
      ];

      await retry(user);
      gate.release();

      expect(await screen.findByRole("alertdialog", undefined, { timeout: 4000 })).toHaveTextContent(
        /added to the list/i,
      );
      expect(core.replaced).toEqual([]);
    });

    it("the browser goes offline while Retry reads: the stopped question stays, and Retry later sends it", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      const gate = gateDetail(core);
      const { client, bodies } = stoppedSend(core, false);
      renderChat(client);
      await waitFor(() => screen.getByLabelText(/model$/i));
      await stopFirst(user, "Lost question");
      const online = (value: boolean): void => {
        Object.defineProperty(navigator, "onLine", { value, writable: true, configurable: true });
        act(() => void window.dispatchEvent(new Event(value ? "online" : "offline")));
      };
      try {
        gate.close();
        await retry(user);
        online(false);
        gate.release();
        await act(() => new Promise<void>((r) => setTimeout(r, 1800)));
        expectOrder("Lost question");
        expect(bodies).toHaveLength(1);
      } finally {
        online(true);
      }

      // Held open: one question and one answer while it streams.
      core.answer = { chunks: ["at last"], mode: "hold" };
      await retry(user);

      expect(await screen.findByText("at last", undefined, { timeout: 4000 })).toBeInTheDocument();
      expect(bodies[1]!.user_message_id).toBe(bodies[0]!.user_message_id);
      expectOrder("Lost question");
      expect(answers()).toHaveLength(1);
    });

    it("another question arrived while Retry asked to confirm: nothing is sent", async () => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.addChat(CHAT_ID, { messages: [...OLD] });
      core.answer = { chunks: [], mode: "hold" };
      const gate = gateDetail(core);
      const { client, bodies } = stoppedSend(core, true);
      renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Old A");
      gate.close();
      await stopFirst(user, "Add milk to the list");
      await retry(user);
      gate.release();
      const dialog = await screen.findByRole("alertdialog", undefined, { timeout: 4000 });
      core.chats.get(CHAT_ID)!.messages.push(
        savedMessage(5, "user", "Asked on the phone"),
        savedMessage(6, "assistant", "Answered on the phone"),
      );

      await user.click(within(dialog).getByRole("button", { name: "Retry" }));

      expect(await screen.findByRole("alert")).toHaveTextContent(STALE_HISTORY_COPY);
      expect(bodies).toHaveLength(1);
      expect(core.replaced).toEqual([]);
    });

    // Core still writes the answer: no steps yet, so nobody knows what it will change.
    it.each(["before", "after"] as const)(
      "Core still writes the answer, read %s Retry is pressed: it asks first",
      async (read) => {
        const user = userEvent.setup();
        const core = new FakeChatCore();
        core.addChat(CHAT_ID, { messages: [...OLD] });
        core.answer = { chunks: [], mode: "hold" };
        const gate = gateDetail(core);
        const { client, bodies } = stoppedSend(core, true);
        renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
        await screen.findByText("Old A");
        if (read === "after") gate.close();
        const gets = core.detailGets.length;
        await stopFirst(user, "Add milk to the list");
        if (read === "before") {
          await waitFor(() => expect(core.detailGets.length).toBeGreaterThan(gets));
          await new Promise((r) => setTimeout(r, 50));
        }

        core.answer = { chunks: ["again"] };
        await retry(user);
        gate.release();

        const dialog = await screen.findByRole("alertdialog", undefined, { timeout: 4000 });
        expect(bodies).toHaveLength(1);
        expect(core.replaced).toEqual([]);

        await user.click(within(dialog).getByRole("button", { name: "Retry" }));
        await waitFor(() => expect(core.replaced).toEqual([bodies[0]!.user_message_id]));
      },
    );
  });

  it.each(["signed out", "still signed in"] as const)(
    "an edit refused after the page closed, %s: only a signed-in member keeps a draft",
    async (who) => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Roof Q"), savedMessage(2, "assistant", "Roof A")] });
      let answer: (res: Response) => void = () => undefined;
      let sends = 0;
      const client = buildClient({
        core,
        chat: () => {
          sends += 1;
          return new Promise<Response>((resolve) => (answer = resolve));
        },
      });
      const view = renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Roof A");
      await user.click(screen.getByRole("button", { name: "Edit" }));
      const edit = screen.getByDisplayValue("Roof Q");
      await user.type(edit, " again");
      await user.click(within(edit.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));
      await waitFor(() => expect(sends).toBe(1));

      view.unmount();
      if (who === "signed out") {
        client.setSessionUserId(null);
        await drafts.clearAllDrafts();
      }
      answer(jsonResponse(503, { detail: { error: "conversation_store_unavailable" } }));
      await new Promise((r) => setTimeout(r, 100));

      expect(await drafts.getDraft(drafts.makeChatDraftKey(CHAT_ID))).toBe(
        who === "signed out" ? undefined : "Roof Q again",
      );
    },
  );

  it.each(["read back", "not read back"] as const)(
    "after a lost connection (question %s), the same words asked again are a new question",
    async (how) => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Old Q"), savedMessage(2, "assistant", "Old A")] });
      const bodies: Array<Record<string, unknown>> = [];
      const url = new URL("/api/v1/chat/completions", "http://x");
      const client = buildClient({
        core,
        chat: async (init) => {
          bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
          if (bodies.length > 1) return core.handle(url, init) as Response;
          void core.handle(url, init);
          core.finalize(CHAT_ID, "complete", "Saved answer");
          if (how === "not read back") core.detailMode = { status: 500 };
          throw new TypeError("Failed to fetch");
        },
      });
      renderChat(client, undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Old A");
      core.answer = { chunks: [], mode: "hold" };
      await sendText(user, "Add milk");

      if (how === "read back") {
        await screen.findByText("Saved answer");
      } else {
        await screen.findByRole("alert");
        // Still unread, so it goes with the same id and Core says it has it.
        await sendText(user, "Add milk");
        await waitFor(() => expect(bodies).toHaveLength(2));
        expect(bodies[1]!.user_message_id).toBe(bodies[0]!.user_message_id);
        core.detailMode = "ok";
        act(() => {
          focusManager.setFocused(false);
          focusManager.setFocused(true);
        });
        await screen.findByText("Saved answer");
        focusManager.setFocused(undefined);
      }

      for (const reply of ["First again", "Second again"]) {
        const sent = bodies.length;
        core.answer = { chunks: [reply] };
        await sendText(user, "Add milk");
        await waitFor(() => expect(bodies).toHaveLength(sent + 1));
        expect(bodies.slice(0, sent).map((b) => b.user_message_id)).not.toContain(bodies[sent]!.user_message_id);
        expect(await screen.findByText(reply)).toBeInTheDocument();
      }
    },
  );

  it.each(["Regenerate", "Edit"] as const)(
    "%s pressed just before another chat is opened does nothing there",
    async (how) => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.addChat(OTHER_ID, { title: "Garden", messages: [savedMessage(1, "user", "Garden Q"), savedMessage(2, "assistant", "Garden A")] });
      core.addChat(CHAT_ID, { title: "Roof", messages: [savedMessage(3, "user", "Roof Q"), savedMessage(4, "assistant", "Roof A")] });
      const gate = gateDetail(core);
      renderChat(buildClient({ core }), undefined, { path: `/chat/${CHAT_ID}` });
      await screen.findByText("Roof A");

      gate.close();
      if (how === "Regenerate") await user.click(screen.getByRole("button", { name: "Regenerate" }));
      else {
        await user.click(screen.getByRole("button", { name: "Edit" }));
        const edit = screen.getByDisplayValue("Roof Q");
        await user.click(within(edit.closest('[data-slot="edit-question"]') as HTMLElement).getByRole("button", { name: "Send" }));
      }
      await user.click(await screen.findByTitle("Garden"));
      gate.release();

      await screen.findByText("Garden A");
      await new Promise((r) => setTimeout(r, 80));
      expect(core.chatBodies).toHaveLength(0);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    },
  );
});
