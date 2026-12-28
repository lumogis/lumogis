// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — the chat page's side of voice mode: the REAL `sendTurn` and `useVoiceSend`, with
// the voice hook mocked so a test can hand the page's `send` a sink the way the loop does
// (the loop itself is tested in tests/features/voice). Core is FakeChatCore, which refuses a
// stale `after_message_id` the way Core does.

import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { VOICE_OFFLINE, VOICE_SEND_FAILED_COPY } from "../../../src/copy/voice";
import { ChatPage } from "../../../src/features/chat/ChatPage";
import { setLastOpenConversationId } from "../../../src/features/chat/useConversations";
import type { VoiceTurnSink } from "../../../src/features/voice/voiceLoop";
import { FakeChatCore, json, savedMessage } from "../../helpers/fakeChatCore";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { SidebarSlotHarness } from "../../helpers/sidebarSlotHarness";

type SendFn = (text: string, sink: VoiceTurnSink, o: { afterStop: boolean }) => Promise<void>;
const page = { send: null as SendFn | null, close: vi.fn(), stop: null as (() => void) | null };

vi.mock("../../../src/features/voice/useVoiceMode", () => ({
  useVoiceMode: (args: { send: SendFn; stopAnswer: () => void }) => {
    page.send = args.send;
    page.stop = args.stopAnswer;
    return {
      supported: false,
      open: () => undefined,
      close: page.close,
      interrupt: () => undefined,
      tryAgain: () => undefined,
      isOpen: false,
      snapshot: { state: "off", mode: "text", level: 0, transcript: "", answerText: "", error: null, notice: null, fatal: false, heard: false, bargeIn: "tap", debug: { droppedFrames: 0 } },
    };
  },
}));
vi.mock("../../../src/features/setup/useModelDownload", () => ({ useModelDownload: () => null }));

const CHAT_ID = "11111111-1111-4111-8111-111111111111";

function sink(): VoiceTurnSink & { ends: Array<[string, string | undefined, string | undefined]>; deltas: string[]; ctrl: AbortController } {
  const ctrl = new AbortController();
  const ends: Array<[string, string | undefined, string | undefined]> = [];
  const deltas: string[] = [];
  return {
    ctrl,
    ends,
    deltas,
    signal: ctrl.signal,
    onDelta: (d) => void deltas.push(d),
    onEnd: (o, copy, code) => void ends.push([o, copy, code]),
  };
}

function build(core: FakeChatCore, chat?: (init?: RequestInit) => Response | Promise<Response> | undefined) {
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = String(input);
    const path = new URL(url, "http://x").pathname;
    if (url.includes("/auth/refresh"))
      return json(200, {
        access_token: "ax-1",
        token_type: "bearer",
        expires_in: 900,
        user: { id: "u1", email: "alice@home.lan", role: "user" },
      });
    if (url.includes("/auth/me")) return json(200, { id: "u1", email: "alice@home.lan", role: "user" });
    if (path === "/api/v1/documents") return json(200, { documents: [] });
    if (url.endsWith("/api/v1/models"))
      return json(200, { models: [{ id: "m", label: "M", is_local: true, enabled: true, provider: "ollama" }] });
    if (url.includes("/api/v1/me/privacy-mode"))
      return json(200, {
        instance: { privacy_mode: "local_only", privacy_effective: "local_only" },
        user_restriction: "inherit",
        privacy_effective: "local_only",
        choices: ["local_only"],
      });
    if (url.includes("/api/v1/me/instructions"))
      return json(200, { about_you: "", answer_style: "", enabled: true, active: false, limits: { about_you: 1000, answer_style: 1000 }, updated_at: null });
    if (url.includes("/api/v1/me/wow-state"))
      return json(200, { entities_ready: false, top_entities: [], wow_dismissed_at: null, onboarding_completed_at: "2026-01-01T00:00:00Z" });
    if (url.endsWith("/api/v1/chat/followups")) return json(200, { suggestions: [], skipped: null });
    if (path === "/api/v1/conversations/search") return json(200, { results: [], next_cursor: null });
    if (url.endsWith("/api/v1/chat/completions") && chat !== undefined) {
      const answered = chat(init);
      if (answered !== undefined) return answered;
    }
    const answered = core.handle(new URL(url, "http://x"), init);
    if (answered !== undefined) return answered;
    if (path === "/api/v1/projects") return json(200, { projects: [] });
    if (path === "/api/v1/conversations") return json(200, { conversations: [] });
    throw new Error(`unexpected fetch: ${url}`);
  });
  return { client: new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch }), tokens, fetchImpl };
}

function render(client: ApiClient, tokens: AccessTokenStore, path = "/chat") {
  return renderWithRouter(
    <AuthProvider client={client} tokens={tokens}>
      <SidebarSlotHarness>
        <Routes>
          <Route path="/chat/:conversationId?" element={<ChatPage key="saved" />} />
        </Routes>
      </SidebarSlotHarness>
    </AuthProvider>,
    { initialEntries: [path] },
  );
}

beforeEach(async () => {
  seedSignedInDevice("u1");
  globalThis.sessionStorage.clear();
  setLastOpenConversationId(null);
  page.send = null;
  page.close.mockClear();
  await clear();
});
afterEach(() => vi.restoreAllMocks());

async function ready(): Promise<SendFn> {
  await waitFor(() => expect(page.send).not.toBeNull());
  return (...a) => page.send!(...a);
}

function existingChat(core: FakeChatCore): void {
  core.addChat(CHAT_ID, { messages: [savedMessage(1, "user", "Earlier"), savedMessage(2, "assistant", "Reply")] });
}

describe("ChatPage — a voice send", () => {
  it("posts voice:true, leaves the composer alone and reports exactly one complete end", async () => {
    const core = new FakeChatCore();
    core.answer = { chunks: ["Peas ", "and bread."] };
    existingChat(core);
    const { client, tokens } = build(core);
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    await userEvent.setup().type(screen.getByLabelText(/^message$/i), "half typed");
    const send = await ready();
    const s = sink();
    await act(async () => {
      await send("What is in the freezer list?", s, { afterStop: false });
    });
    expect(core.chatBodies.at(-1)).toMatchObject({ voice: true, conversation_id: CHAT_ID });
    expect(s.deltas.join("")).toBe("Peas and bread.");
    expect(s.ends).toEqual([["complete", undefined, undefined]]);
    expect((screen.getByLabelText(/^message$/i) as HTMLTextAreaElement).value).toBe("half typed");
  });

  it("LUM-1188: a model error ends the voice turn as an error with the sentence, which is not passed on as answer text", async () => {
    const core = new FakeChatCore();
    core.answer = { chunks: [], modelError: "The model could not answer." };
    existingChat(core);
    const { client, tokens } = build(core);
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    const send = await ready();
    const s = sink();
    await act(async () => {
      await send("What is in the freezer list?", s, { afterStop: false });
    });
    expect(s.deltas).toEqual([]);
    expect(s.ends).toEqual([["error", "The model could not answer.", undefined]]);
  });

  it("offline: no request, and one error end with the offline copy", async () => {
    const core = new FakeChatCore();
    existingChat(core);
    const { client, tokens } = build(core);
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    const send = await ready();
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await act(async () => {
      window.dispatchEvent(new Event("offline"));
    });
    const before = core.chatBodies.length;
    const s = sink();
    await act(async () => {
      await send("What is in the freezer list?", s, { afterStop: false });
    });
    expect(core.chatBodies.length).toBe(before);
    expect(s.ends).toEqual([["error", VOICE_OFFLINE, undefined]]);
  });

  it("a 503 before anything was saved ends once with the page's copy and leaves no Retry bubble", async () => {
    const core = new FakeChatCore();
    existingChat(core);
    const { client, tokens } = build(core, () => json(503, { detail: { error: "llm_provider_unavailable" } }));
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    const send = await ready();
    const s = sink();
    await act(async () => {
      await send("Anything?", s, { afterStop: false });
    });
    expect(s.ends).toHaveLength(1);
    expect(s.ends[0]?.[0]).toBe("error");
    expect(s.ends[0]?.[1]).toMatch(/unavailable/i);
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull();
    expect(screen.queryByText("Anything?")).toBeNull();
  });

  it("409 conversation_not_found ends in an error and does not refill the composer", async () => {
    const core = new FakeChatCore();
    existingChat(core);
    const { client, tokens } = build(core);
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    core.deleted.add(CHAT_ID);
    const send = await ready();
    const s = sink();
    await act(async () => {
      await send("Anyone there?", s, { afterStop: false });
    });
    expect(s.ends).toEqual([["error", VOICE_SEND_FAILED_COPY, undefined]]);
    expect((screen.queryByLabelText(/^message$/i) as HTMLTextAreaElement | null)?.value ?? "").toBe("");
  });

  it("interrupt then ask again: a second request goes out, in the same chat, from the saved leaf", async () => {
    const core = new FakeChatCore();
    existingChat(core);
    core.answer = { chunks: ["Starting to answer"], mode: "hold" };
    const { client, tokens } = build(core);
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    const send = await ready();
    const first = sink();
    const run1 = send("First question", first, { afterStop: false });
    await waitFor(() => expect(first.deltas.length).toBeGreaterThan(0));
    // The interrupt: the loop aborts the sink's signal, then the page's Stop runs.
    first.ctrl.abort();
    act(() => page.stop?.());
    await act(async () => {
      await run1;
    });
    expect(first.ends.map((e) => e[0])).toEqual(["stopped"]);
    core.finalize(CHAT_ID, "stopped", "Starting to answer");
    core.answer = { chunks: ["Second answer"] };
    const second = sink();
    await act(async () => {
      await send("Second question", second, { afterStop: true });
    });
    expect(core.chatBodies).toHaveLength(2);
    const body = core.chatBodies.at(-1) as Record<string, unknown>;
    expect(body.conversation_id).toBe(CHAT_ID);
    expect(body.after_message_id).not.toBeNull();
    expect(second.ends.map((e) => e[0])).toEqual(["complete"]);
  });

  it("closing voice mode (the sink's signal aborted) does not stop an answer already being written", async () => {
    const core = new FakeChatCore();
    existingChat(core);
    core.answer = { chunks: ["Still ", "writing"] };
    const { client, tokens } = build(core);
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    const send = await ready();
    const s = sink();
    const run = send("A question", s, { afterStop: false });
    await waitFor(() => expect(s.deltas.length).toBeGreaterThan(0));
    s.ctrl.abort(); // close(): the signal only, no Stop
    await act(async () => {
      await run;
    });
    expect(s.deltas.join("")).toBe("Still writing");
    expect(s.ends.map((e) => e[0])).toEqual(["complete"]);
  });

  it("a sink aborted before the request goes out makes no request and ends 'stopped' once", async () => {
    const core = new FakeChatCore();
    existingChat(core);
    const { client, tokens } = build(core);
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    const send = await ready();
    const s = sink();
    s.ctrl.abort();
    await act(async () => {
      await send("Never sent", s, { afterStop: true });
    });
    expect(core.chatBodies).toHaveLength(0);
    expect(s.ends.map((e) => e[0])).toEqual(["stopped"]);
  });

  it("one stale_history, then success: two requests, one 'complete' for the loop", async () => {
    const core = new FakeChatCore();
    existingChat(core);
    core.answer = { chunks: ["Finally."] };
    let calls = 0;
    const { client, tokens } = build(core, () => {
      calls += 1;
      return calls === 1 ? json(409, { detail: { error: "stale_history" } }) : undefined;
    });
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    const send = await ready();
    const s = sink();
    await act(async () => {
      await send("Ask once more", s, { afterStop: true });
    });
    expect(calls).toBe(2);
    expect(s.ends.map((e) => e[0])).toEqual(["complete"]);
  });

  it("stale_history twice ends once with the default error copy", async () => {
    const core = new FakeChatCore();
    existingChat(core);
    const { client, tokens } = build(core, () => json(409, { detail: { error: "stale_history" } }));
    render(client, tokens, `/chat/${CHAT_ID}`);
    await screen.findByText("Reply");
    const send = await ready();
    const s = sink();
    await act(async () => {
      await send("Ask", s, { afterStop: true });
    });
    expect(s.ends).toEqual([["error", VOICE_SEND_FAILED_COPY, undefined]]);
  });
});
