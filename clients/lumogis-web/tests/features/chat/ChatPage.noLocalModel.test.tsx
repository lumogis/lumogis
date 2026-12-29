// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1224 — chat in a home without a model on this computer, through the real ChatPage.
// What matters is the request that leaves the page: the page never names an online model by
// itself (a named model gets everything), a question that has to stay home says so
// (`stay_home`), and a temporary chat tells Core that it holds answers from home
// (`history_from_home`). What Core does with these is proved by orchestrator tests.

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatRoute } from "../../../src/api/chat";
import { ApiClient } from "../../../src/api/client";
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
const model = (id: string, label: string, over: object = {}) => ({
  id,
  label,
  is_local: false,
  enabled: true,
  provider: "x",
  accepts_images: false,
  ...over,
});
const AUTO = model("auto", "Auto", { provider: "lumogis" });
const AUTO_OFF = { ...AUTO, enabled: false };
const LOCAL = model("qwen", "Qwen", { is_local: true });
const CLAUDE = model("claude", "Claude");
const CLAUDE_CLEANED = model("claude", "Claude", { enabled: false, disabled_reason: "privacy_mode" });

const HOME: ChatRoute = { path: "local", auto: true, model: "qwen", reasons: [], kept_local_sent: false };
const ONLINE: ChatRoute = { path: "cloud", auto: true, model: "claude", reasons: [], kept_local_sent: false };

let chats: FakeChatCore;
let cleaned: FakeCleanedCore;
let catalog: Record<string, unknown>;

beforeEach(async () => {
  seedSignedInDevice("u1");
  globalThis.sessionStorage.clear();
  setLastOpenConversationId(null);
  await clear();
  chats = new FakeChatCore();
  chats.answer = { chunks: ["An answer."] };
  cleaned = new FakeCleanedCore(chats);
  catalog = { models: [AUTO, CLAUDE], default_model_id: null, auto_online_only: true, auto_can_go_online: true };
});

async function api(input: RequestInfo, init?: RequestInit): Promise<Response> {
  const url = new URL(String(input), "http://x");
  const path = url.pathname;
  if (path.includes("/auth/refresh"))
    return json(200, { access_token: "a", token_type: "bearer", expires_in: 900, user: { id: "u1", email: "a@b.c", role: "user" } });
  if (path.includes("/auth/me")) return json(200, { id: "u1", email: "a@b.c", role: "user" });
  if (path === "/api/v1/models") return json(200, catalog);
  if (path === "/api/v1/documents") return json(200, { documents: [] });
  if (path.includes("/me/privacy-mode"))
    return json(200, {
      instance: { privacy_mode: "allow_cloud", privacy_effective: "allow_cloud" },
      user_restriction: "inherit",
      privacy_effective: "allow_cloud",
      choices: ["local_only", "allow_lookups", "allow_cloud"],
      health_online: false,
    });
  if (path.endsWith("/chat/followups")) return json(200, { suggestions: ["And tomorrow?"], skipped: null });
  const answered = (await cleaned.handle(url, init)) ?? chats.handle(url, init);
  if (answered !== undefined) return answered;
  return json(404, { detail: "not here" });
}

function open(path = "/chat") {
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: vi.fn(api) as unknown as typeof fetch });
  const user = userEvent.setup();
  renderWithRouter(
    <AuthProvider client={client} tokens={tokens}>
      <SidebarSlotHarness>
        <Routes>
          <Route path="/chat/temporary" element={<ChatPage key="temporary" temporary />} />
          <Route path="/chat/:conversationId?" element={<ChatPage key="saved" />} />
        </Routes>
      </SidebarSlotHarness>
    </AuthProvider>,
    { initialEntries: [{ pathname: path }] },
  );
  return user;
}

const box = (): HTMLTextAreaElement => screen.getByLabelText(/^message$/i);
const picker = (): Promise<HTMLElement> => screen.findByRole("combobox", { name: "Model" });

/** The model list is on the page. */
async function loaded(): Promise<void> {
  await waitFor(() => expect(screen.queryByText("Loading models…")).toBeNull());
}

async function ask(user: ReturnType<typeof userEvent.setup>, text: string): Promise<void> {
  await user.type(box(), text);
  await user.click(screen.getByRole("button", { name: /^send/i }));
}

async function sent(count: number): Promise<Array<Record<string, unknown>>> {
  await waitFor(() => expect(chats.chatBodies).toHaveLength(count));
  await screen.findByRole("button", { name: /^send/i });
  return chats.chatBodies;
}

function savedChat(chatModel: string): void {
  chats.addChat(CHAT, {
    model: chatModel,
    messages: [savedMessage(1, "user", "Hello"), savedMessage(2, "assistant", "Hi", { model: "qwen", route: HOME })],
  });
}

describe("the page never names an online model by itself", () => {
  it.each(["/chat", "/chat/temporary"])("%s: Auto listed as off, an online model on: the request names auto", async (path) => {
    catalog = { models: [AUTO_OFF, CLAUDE], default_model_id: null };
    const user = open(path);
    await loaded();
    expect(await picker()).toHaveValue("auto");
    await ask(user, "Hello?");
    expect((await sent(1))[0]!.model).toBe("auto");
  });

  it("a saved chat on Auto stays there, also when the household default is online", async () => {
    catalog = { models: [AUTO_OFF, CLAUDE], default_model_id: "claude" };
    savedChat("auto");
    const user = open(`/chat/${CHAT}`);
    await screen.findByText("Hi");
    await loaded();
    expect(await picker()).toHaveValue("auto");
    await ask(user, "And now?");
    expect((await sent(1))[0]!.model).toBe("auto");
  });

  it("a saved chat on a model at home that is off does not move to the online default", async () => {
    catalog = { models: [AUTO_OFF, { ...LOCAL, enabled: false }, CLAUDE], default_model_id: "claude" };
    savedChat("qwen");
    const user = open(`/chat/${CHAT}`);
    await screen.findByText("Hi");
    await loaded();
    await ask(user, "And now?");
    expect((await sent(1))[0]!.model).toBe("qwen");
  });

  it("a new chat started from a chat on a model that is off does not take the online default", async () => {
    catalog = { models: [AUTO_OFF, { ...LOCAL, enabled: false }, CLAUDE], default_model_id: "claude" };
    savedChat("qwen");
    const user = open(`/chat/${CHAT}`);
    await screen.findByText("Hi");
    await loaded();
    await user.click(screen.getAllByRole("button", { name: "New chat" })[0]!);
    await waitFor(() => expect(screen.queryByText("Hi")).toBeNull());
    await ask(user, "Hello?");
    expect((await sent(1))[0]!.model).toBe("auto");
  });

  it("a saved chat whose model is gone stays put when Auto answers online only", async () => {
    savedChat("llama");
    const real = chats.handle.bind(chats);
    const refused: Array<Record<string, unknown>> = [];
    vi.spyOn(chats, "handle").mockImplementation((url, init) => {
      if (url.pathname !== "/api/v1/chat/completions") return real(url, init);
      refused.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      return json(400, { detail: "invalid_model:llama" });
    });
    const user = open(`/chat/${CHAT}`);
    await screen.findByText("Hi");
    await loaded();
    await ask(user, "And now?");
    expect(
      await screen.findByText("This chat used a model that is no longer here. Pick another one below."),
    ).toBeInTheDocument();
    expect(refused.map((b) => b.model)).toEqual(["llama"]);
    // The question is kept on the page, with Retry.
    expect(screen.getByText("Not sent")).toBeInTheDocument();
    expect(screen.getByText("And now?")).toBeInTheDocument();
  });

  it("the model list failed to load: the request names auto", async () => {
    catalog = {};
    const real = api;
    const user = (() => {
      const tokens = new AccessTokenStore();
      const client = new ApiClient({
        tokens,
        fetchImpl: (async (i: RequestInfo, o?: RequestInit) =>
          String(i).endsWith("/api/v1/models") ? json(500, {}) : real(i, o)) as typeof fetch,
      });
      renderWithRouter(
        <AuthProvider client={client} tokens={tokens}>
          <SidebarSlotHarness>
            <ChatPage />
          </SidebarSlotHarness>
        </AuthProvider>,
        { initialEntries: ["/chat"] },
      );
      return userEvent.setup();
    })();
    await screen.findByRole("button", { name: "Retry" });
    await ask(user, "Hello?");
    expect((await sent(1))[0]!.model).toBe("auto");
  });

  it("a new chat starts on Auto that answers online, and says what stays here", async () => {
    const user = open();
    await loaded();
    expect(await picker()).toHaveValue("auto");
    // Said on the page, not only to a screen reader.
    expect(screen.getByTestId("auto-online-only")).toHaveTextContent(
      "Uses your online AI. Passages from your documents and your saved facts can go with a question; emails, photos and memories stay here.",
    );
    await ask(user, "Hello?");
    expect((await sent(1))[0]).toMatchObject({ model: "auto" });
  });

  it("nothing can answer: says what to do, keeps the question, and the composer still works", async () => {
    catalog = { models: [AUTO_OFF], default_model_id: null };
    const real = chats.handle.bind(chats);
    const refused: Array<Record<string, unknown>> = [];
    vi.spyOn(chats, "handle").mockImplementation((url, init) => {
      if (url.pathname !== "/api/v1/chat/completions") return real(url, init);
      refused.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      return json(503, { detail: { error: "no_local_model" } });
    });
    const user = open();
    await loaded();
    expect(screen.getByRole("link", { name: /No model available/ })).toBeInTheDocument();
    expect(box()).toBeEnabled();
    await ask(user, "Hello?");
    expect(
      await screen.findByText("No AI model can answer yet. An admin can set one up in Settings → AI models. An online AI key alone isn't enough: online AI must also be allowed in Settings → Privacy."),
    ).toBeInTheDocument();
    expect(refused.map((b) => b.model)).toEqual(["auto"]);
    // The question is kept with Retry, and the box takes the next one.
    expect(screen.getByText("Not sent")).toBeInTheDocument();
    expect(screen.getByText("Hello?")).toBeInTheDocument();
    expect(box()).toBeEnabled();
  });
});

describe("a downloaded copy of the former small model is never picked by the page", () => {
  const OLD = model("llama3.2", "Llama 3.2", { is_local: true, retired: true });

  it.each([
    ["Auto answers online only", AUTO],
    ["Auto is off", AUTO_OFF],
  ])("%s: a new chat starts on Auto", async (_what, auto) => {
    catalog = { models: [auto, OLD, CLAUDE], default_model_id: null, auto_online_only: auto.enabled };
    const user = open();
    await loaded();
    expect(await picker()).toHaveValue("auto");
    await ask(user, "Hello?");
    expect((await sent(1))[0]!.model).toBe("auto");
  });

  it.each([
    ["Auto answers online only", AUTO],
    ["Auto is off", AUTO_OFF],
  ])("%s: a saved chat on a model that is gone does not move to it", async (_what, auto) => {
    catalog = { models: [auto, OLD, CLAUDE], default_model_id: null, auto_online_only: auto.enabled };
    savedChat("llama");
    const user = open(`/chat/${CHAT}`);
    await screen.findByText("Hi");
    await loaded();
    await ask(user, "And now?");
    expect((await sent(1))[0]!.model).toBe("llama");
  });
});

describe("a saved chat stays off online models after another pick", () => {
  it("moves to the model at home, not to the online default, when the pick is switched off", async () => {
    const GPT = model("gpt", "GPT");
    catalog = { models: [AUTO, LOCAL, CLAUDE_CLEANED, GPT], default_model_id: "gpt", cleaned_models: ["claude"] };
    savedChat("qwen");
    const user = open(`/chat/${CHAT}`);
    await screen.findByText("Hi");
    await loaded();
    await user.selectOptions(await picker(), "claude");
    await ask(user, "And now?");
    const send = await screen.findByRole("button", { name: "Send to Claude" });
    cleaned.refuse = { step: "send", status: 403, error: "privacy_mode_blocked" };
    catalog = { ...catalog, models: [AUTO, LOCAL, GPT], cleaned_models: [] };
    await user.click(send);
    await waitFor(async () => expect(await picker()).toHaveValue("qwen"));
  });
});

describe("a temporary chat says what it holds (history_from_home)", () => {
  it.each([
    ["an answer from home", { route: HOME, model: "qwen" }, true],
    ["an answer asked with names hidden", { route: { ...ONLINE, path: "cleaned" as const }, model: "claude" }, true],
    ["an online answer", { route: ONLINE, model: "claude" }, false],
    ["Core's own line", { route: HOME, model: "Lumogis", streamModel: "Lumogis" }, false],
  ])("after %s", async (_what, answer, fromHome) => {
    catalog = { models: [AUTO, LOCAL, CLAUDE], default_model_id: "auto" };
    chats.answer = { chunks: ["An answer."], streamModel: answer.model, ...answer };
    const user = open("/chat/temporary");
    await loaded();
    await ask(user, "First?");
    await sent(1);
    await screen.findByText("An answer.");
    await ask(user, "Second?");
    const bodies = await sent(2);
    expect(bodies[0]).not.toHaveProperty("history_from_home");
    if (fromHome) expect(bodies[1]).toMatchObject({ history_from_home: true });
    else expect(bodies[1]).toMatchObject({ history_from_home: false });
    expect(bodies[1]).not.toHaveProperty("stay_home");
  });
});

describe("a question that has to stay home says so", () => {
  const cleanedOnly = { models: [AUTO, CLAUDE_CLEANED], default_model_id: null, auto_online_only: true, cleaned_models: ["claude"] };

  async function pickClaude(user: ReturnType<typeof userEvent.setup>): Promise<void> {
    const select = await picker();
    await waitFor(() => expect(within(select).getByRole("option", { name: "Claude", hidden: true })).toBeTruthy());
    await user.selectOptions(select, "claude");
  }

  it.each(["/chat", "/chat/temporary"])("%s: Answer at home sends stay_home", async (path) => {
    catalog = cleanedOnly;
    cleaned.reason = "health";
    const user = open(path);
    await pickClaude(user);
    await ask(user, "What helps against a cough?");
    await user.click(await screen.findByRole("button", { name: "Answer at home" }));
    expect((await sent(1))[0]).toMatchObject({ model: "auto", stay_home: true });
  });

  it("a temporary question answered at home and not sent stays home on Retry", async () => {
    catalog = { ...cleanedOnly, models: [AUTO, LOCAL, CLAUDE_CLEANED] };
    cleaned.reason = "health";
    const real = chats.handle.bind(chats);
    const bodies: Array<Record<string, unknown>> = [];
    vi.spyOn(chats, "handle").mockImplementation((url, init) => {
      if (url.pathname !== "/api/v1/chat/completions") return real(url, init);
      bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      return bodies.length === 1 ? json(503, { detail: { error: "local_ai_unreachable" } }) : real(url, init);
    });
    const user = open("/chat/temporary");
    await pickClaude(user);
    await ask(user, "What helps against a cough?");
    await user.click(await screen.findByRole("button", { name: "Answer at home" }));
    await user.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies.map((b) => b.stay_home)).toEqual([true, true]);
  });

  it.each(["/chat", "/chat/temporary"])(
    "%s: without a model at home, what Core called a command still may not go online",
    async (path) => {
      catalog = cleanedOnly;
      cleaned.command = true;
      const user = open(path);
      await pickClaude(user);
      await ask(user, "Find me a bike");
      expect((await sent(1))[0]).toMatchObject({ model: "auto", stay_home: true });
    },
  );

  it("with a model at home a command goes the ordinary way", async () => {
    catalog = { ...cleanedOnly, models: [AUTO, LOCAL, CLAUDE_CLEANED], auto_online_only: false };
    cleaned.command = true;
    const user = open();
    await pickClaude(user);
    await ask(user, "Find me a bike");
    expect((await sent(1))[0]).not.toHaveProperty("stay_home");
  });

  it.each(["Regenerate", "Continue"])(
    "without a model at home, %s with a to-be-checked model picked stays home",
    async (name) => {
      catalog = cleanedOnly;
      chats.addChat(CHAT, {
        model: "auto",
        messages: [
          savedMessage(1, "user", "Hello"),
          savedMessage(2, "assistant", "Half an answer", { model: "qwen", route: HOME, cut_off: name === "Continue" }),
        ],
      });
      const user = open(`/chat/${CHAT}`);
      await screen.findByText("Half an answer");
      await pickClaude(user);
      await user.click(await screen.findByRole("button", { name }));
      expect((await sent(1))[0]).toMatchObject({ model: "auto", stay_home: true });
    },
  );
});
