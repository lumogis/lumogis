// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-56 — "Search the web" in the chat, in Lumogis Web: the + menu row, the pill, which sends
// carry `web_search: true`, and what drops the toggle. Whether a search really happens (the
// privacy level, the query writer, the rate limit, the sanitiser) is decided by Core and proven
// by its tests; the shell flag here is only what Core says.

import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { Route, Routes, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { refreshShellState } from "../../../src/api/meShell";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { help } from "../../../src/copy/help";
import { privacyWords } from "../../../src/features/admin/privacyWords";
import { ChatPage } from "../../../src/features/chat/ChatPage";
import { setLastOpenConversationId } from "../../../src/features/chat/useConversations";
import { FakeChatCore, savedMessage } from "../../helpers/fakeChatCore";
import { jsonResponse } from "../../helpers/jsonResponse";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { SidebarSlotHarness } from "../../helpers/sidebarSlotHarness";

const CHAT_A = "11111111-1111-4111-8111-111111111111";
const CHAT_B = "22222222-2222-4222-8222-222222222222";

const shellFlags = { available: true };

const WEB_STEP = { kind: "web" as const, label: "Searched the web", query: "next full moon", count: 2, ran: true };

function shellBody() {
  return {
    email_connected: false,
    can_act: false,
    pending_approvals: 0,
    voice_available: false,
    online_ai_allowed: false,
    knowledge_graph_on: false,
    web_search_available: shellFlags.available,
    calendar_on: false,
    feeds_on: false,
    paperless_on: false,
    mailbox_count: 0,
    account_label: null,
  };
}

interface Cfg {
  core?: FakeChatCore;
  followups?: (init?: RequestInit) => Promise<Response>;
  chat?: (init?: RequestInit) => Response | Promise<Response>;
}

function buildClient(cfg: Cfg = {}): ApiClient {
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = String(input);
    const path = new URL(url, "http://x").pathname;
    if (url.includes("/auth/refresh"))
      return jsonResponse(200, {
        access_token: "ax-1",
        token_type: "bearer",
        expires_in: 900,
        user: { id: "u1", email: "alice@home.lan", role: "user" },
      });
    if (url.includes("/auth/me")) return jsonResponse(200, { id: "u1", email: "alice@home.lan", role: "user" });
    if (path === "/api/v1/me/shell") return jsonResponse(200, shellBody());
    if (path === "/api/v1/documents") return jsonResponse(200, { documents: [] });
    if (url.endsWith("/api/v1/models"))
      return jsonResponse(200, {
        models: [{ id: "ollama-mistral", label: "Ollama (mistral)", is_local: true, enabled: true, provider: "ollama" }],
      });
    if (url.includes("/api/v1/me/privacy-mode"))
      return jsonResponse(200, {
        instance: { privacy_mode: "allow_lookups", privacy_effective: "allow_lookups" },
        user_restriction: "inherit",
        privacy_effective: "allow_lookups",
        choices: ["local_only", "allow_lookups"],
      });
    if (url.includes("/api/v1/me/instructions"))
      return jsonResponse(200, {
        about_you: "",
        answer_style: "",
        enabled: true,
        active: false,
        limits: { about_you: 1000, answer_style: 1000 },
        updated_at: null,
      });
    if (url.includes("/api/v1/me/wow-state"))
      return jsonResponse(200, {
        entities_ready: false,
        top_entities: [],
        wow_dismissed_at: null,
        onboarding_completed_at: "2026-01-01T00:00:00Z",
      });
    if (url.endsWith("/api/v1/chat/followups"))
      return (cfg.followups ?? (async () => jsonResponse(200, { suggestions: [], skipped: null })))(init);
    if (cfg.core !== undefined && !(cfg.chat !== undefined && url.endsWith("/api/v1/chat/completions"))) {
      const answered = cfg.core.handle(new URL(url, "http://x"), init);
      if (answered !== undefined) return answered;
    }
    if (path === "/api/v1/projects") return jsonResponse(200, { projects: [] });
    if (path === "/api/v1/conversations") return jsonResponse(200, { conversations: [] });
    if (path === "/api/v1/conversations/search") return jsonResponse(200, { results: [], next_cursor: null });
    if (cfg.chat !== undefined && url.endsWith("/api/v1/chat/completions")) return cfg.chat(init);
    throw new Error(`unexpected fetch: ${url}`);
  });
  return new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
}

function NavButtons(): JSX.Element {
  const navigate = useNavigate();
  return (
    <>
      <button type="button" onClick={() => void navigate(`/chat/${CHAT_A}`)}>
        go A
      </button>
      <button type="button" onClick={() => void navigate(`/chat/${CHAT_B}`)}>
        go B
      </button>
    </>
  );
}

function renderChat(client: ApiClient, path = "/chat") {
  return renderWithRouter(
    <AuthProvider client={client} tokens={new AccessTokenStore()}>
      <SidebarSlotHarness>
        <Routes>
          <Route path="/chat/temporary" element={<ChatPage key="temporary" temporary />} />
          <Route path="/chat/:conversationId?" element={<ChatPage key="saved" />} />
        </Routes>
      </SidebarSlotHarness>
      <NavButtons />
    </AuthProvider>,
    { initialEntries: [path] },
  );
}

const PILL = "composer-web-search-pill";
const pill = () => screen.queryByTestId(PILL);

async function openMenu(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.click(await screen.findByRole("button", { name: "Attach a file or photo" }));
}
const webRow = () => screen.queryByRole("menuitemcheckbox", { name: /Search the web/ });

/** Open the + menu and wait for the row: it appears once the shell has answered. */
async function openWebRow(user: ReturnType<typeof userEvent.setup>): Promise<HTMLElement> {
  await openMenu(user);
  return screen.findByRole("menuitemcheckbox", { name: /Search the web/ }, { timeout: 4000 });
}

async function sendText(user: ReturnType<typeof userEvent.setup>, text: string): Promise<void> {
  await user.type(screen.getByLabelText(/^message$/i), text);
  await user.click(screen.getByRole("button", { name: /send/i }));
}

/** Wait for the shell to say whether web search is available, so the row can be judged. */
async function shellLoaded(): Promise<void> {
  await waitFor(() => screen.getByLabelText(/model$/i));
}

function savedWebChat(core: FakeChatCore, id: string, withWebStep: boolean): void {
  core.addChat(id, {
    messages: [
      savedMessage(1, "user", "When is the next full moon?"),
      savedMessage(2, "assistant", "Tuesday.", withWebStep ? { steps: [WEB_STEP] } : {}),
    ],
  });
}

let originalFetch: typeof fetch;
beforeEach(async () => {
  originalFetch = globalThis.fetch;
  seedSignedInDevice("u1");
  shellFlags.available = true;
  globalThis.sessionStorage.clear();
  localStorage.removeItem("lumogis-followups-hidden");
  setLastOpenConversationId(null);
  await clear();
});
afterEach(() => {
  globalThis.fetch = originalFetch;
  vi.restoreAllMocks();
});

describe("the Search the web row", () => {
  it("is in the + menu with its disclosure line when the shell says web search is available", async () => {
    const user = userEvent.setup();
    renderChat(buildClient({ core: new FakeChatCore() }));
    await shellLoaded();
    await openWebRow(user);
    const row = webRow()!;
    expect(row).toHaveAttribute("aria-checked", "false");
    expect(row).toHaveTextContent("Sends a few words from your message to public search engines.");
  });

  it("is not there when web search is not available", async () => {
    shellFlags.available = false;
    const user = userEvent.setup();
    renderChat(buildClient({ core: new FakeChatCore() }));
    await shellLoaded();
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    await openMenu(user);
    await screen.findByRole("menuitem", { name: "Photos" });
    expect(webRow()).toBeNull();
  });

  it("is not there in a temporary chat (it has no + menu at all)", async () => {
    renderChat(buildClient({ core: new FakeChatCore() }), "/chat/temporary");
    await shellLoaded();
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    expect(screen.queryByRole("button", { name: "Attach a file or photo" })).toBeNull();
    expect(pill()).toBeNull();
  });

  it("turning it on shows the pill, and the pill's X turns it off", async () => {
    const user = userEvent.setup();
    renderChat(buildClient({ core: new FakeChatCore() }));
    await shellLoaded();
    await user.click(await openWebRow(user));
    const p = await screen.findByTestId(PILL);
    expect(p).toHaveTextContent("Web search on");
    await user.click(within(p).getByRole("button", { name: "Turn off web search for this chat" }));
    await waitFor(() => expect(pill()).toBeNull());
    await openMenu(user);
    expect(await screen.findByRole("menuitemcheckbox", { name: /Search the web/ })).toHaveAttribute("aria-checked", "false");
  });

  it("the toggle is per chat: another chat starts with it off, and coming back finds it still on", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedWebChat(core, CHAT_A, false);
    savedWebChat(core, CHAT_B, false);
    renderChat(buildClient({ core }), `/chat/${CHAT_A}`);
    await screen.findByText("Tuesday.");
    await user.click(await openWebRow(user));
    await screen.findByTestId(PILL);

    await user.click(screen.getByRole("button", { name: "go B" }));
    await waitFor(() => expect(pill()).toBeNull());
    await user.click(screen.getByRole("button", { name: "go A" }));
    await waitFor(() => expect(pill()).not.toBeNull());
  });
});

describe("which sends carry web_search", () => {
  it("a composer send carries it while the toggle is on, and says Searching the web… until the first chunk", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    let release: (() => void) | undefined;
    const gate = new Promise<void>((r) => (release = r));
    const client = buildClient({
      core,
      chat: async (init) => {
        await gate;
        return core.handle(new URL("http://x/api/v1/chat/completions"), init)!;
      },
    });
    renderChat(client);
    await shellLoaded();
    await user.click(await openWebRow(user));
    await screen.findByTestId(PILL);
    await sendText(user, "When is the next full moon?");
    expect(await screen.findByText("Searching the web…")).toBeInTheDocument();
    release?.();
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.web_search).toBe(true);
    await waitFor(() => expect(screen.queryByText("Searching the web…")).toBeNull());
    // Still on for the next question of this chat.
    expect(pill()).not.toBeNull();
  });

  it("a send without the toggle has no web_search key at all", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    renderChat(buildClient({ core }));
    await shellLoaded();
    await sendText(user, "Hello");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect("web_search" in core.chatBodies[0]!).toBe(false);
    expect(screen.queryByText("Searching the web…")).toBeNull();
  });

  it("a tapped follow-up suggestion sends WITHOUT it while the toggle is on", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    const calls: Array<(items: string[]) => void> = [];
    const followups = (): Promise<Response> =>
      new Promise((resolve) => calls.push((items) => resolve(jsonResponse(200, { suggestions: items, skipped: null }))));
    renderChat(buildClient({ core, followups }));
    await shellLoaded();
    await user.click(await openWebRow(user));
    await screen.findByTestId(PILL);
    await sendText(user, "When is the next full moon?");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.web_search).toBe(true);

    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => calls[0]!(["And in Paris?"]));
    await user.click(await screen.findByRole("button", { name: "And in Paris?" }));
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect("web_search" in core.chatBodies[1]!).toBe(false);
    // The toggle itself is untouched: the next typed question searches again.
    expect(pill()).not.toBeNull();
  });

  it("Regenerate searches again only when the toggle is on AND the answer it replaces has a web step", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedWebChat(core, CHAT_A, true);
    savedWebChat(core, CHAT_B, false);
    core.answer = { chunks: ["Again."] };
    renderChat(buildClient({ core }), `/chat/${CHAT_A}`);
    await screen.findByText("Tuesday.");
    await user.click(await openWebRow(user));
    await screen.findByTestId(PILL);
    await user.click(screen.getAllByRole("button", { name: "Regenerate" })[0]!);
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect(core.chatBodies[0]!.web_search).toBe(true);

    // Chat B's answer was not searched: even with the toggle on, Regenerate does not search.
    await user.click(screen.getByRole("button", { name: "go B" }));
    await screen.findByText("Tuesday.");
    await user.click(await openWebRow(user));
    await screen.findByTestId(PILL);
    await user.click(screen.getAllByRole("button", { name: "Regenerate" })[0]!);
    await waitFor(() => expect(core.chatBodies).toHaveLength(2));
    expect("web_search" in core.chatBodies[1]!).toBe(false);
  });

  it("Regenerate of a searched answer with the toggle off does not search", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    savedWebChat(core, CHAT_A, true);
    renderChat(buildClient({ core }), `/chat/${CHAT_A}`);
    await screen.findByText("Tuesday.");
    await user.click(screen.getAllByRole("button", { name: "Regenerate" })[0]!);
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    expect("web_search" in core.chatBodies[0]!).toBe(false);
  });
});

describe("what drops the toggle", () => {
  it("the shell refetch says web search is no longer available: the pill and the row go", async () => {
    const user = userEvent.setup();
    renderChat(buildClient({ core: new FakeChatCore() }));
    await shellLoaded();
    await user.click(await openWebRow(user));
    await screen.findByTestId(PILL);

    shellFlags.available = false;
    await act(async () => refreshShellState());
    await waitFor(() => expect(pill()).toBeNull());
    await openMenu(user);
    await screen.findByRole("menuitem", { name: "Photos" });
    expect(webRow()).toBeNull();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());

    // Available again later: it comes back OFF.
    shellFlags.available = true;
    await act(async () => refreshShellState());
    expect(await openWebRow(user)).toHaveAttribute("aria-checked", "false");
    expect(pill()).toBeNull();
  });

  it.each(["Web search is off", "Web search is off at your privacy level"])(
    "a turn whose web step comes back not run with %s turns the toggle off",
    async (label) => {
      const user = userEvent.setup();
      const core = new FakeChatCore();
      core.answer = { chunks: ["No search."], steps: [{ kind: "web", label, ran: false }] };
      renderChat(buildClient({ core }));
      await shellLoaded();
      await user.click(await openWebRow(user));
      await screen.findByTestId(PILL);
      await sendText(user, "When is the next full moon?");
      await waitFor(() => expect(core.chatBodies).toHaveLength(1));
      await waitFor(() => expect(pill()).toBeNull());
    },
  );

  it("another not-run web step (the search words looked private) leaves the toggle on", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = {
      chunks: ["Not searched."],
      steps: [{ kind: "web", label: "Did not search: the search words looked private", ran: false }],
    };
    renderChat(buildClient({ core }));
    await shellLoaded();
    await user.click(await openWebRow(user));
    await screen.findByTestId(PILL);
    await sendText(user, "My account is 123");
    await waitFor(() => expect(core.chatBodies).toHaveLength(1));
    await screen.findByText("Not searched.");
    expect(pill()).not.toBeNull();
  });
});

describe("what a searched answer shows", () => {
  it("lists the pages that reached the model as outside links under Web, and the step with its query", async () => {
    const user = userEvent.setup();
    const core = new FakeChatCore();
    core.answer = {
      chunks: ["Tuesday."],
      steps: [WEB_STEP],
      webSources: [{ url: "https://example.org/moon", title: "Moon calendar", host: "example.org" }],
    };
    renderChat(buildClient({ core }));
    await shellLoaded();
    await user.click(await openWebRow(user));
    await screen.findByTestId(PILL);
    await sendText(user, "When is the next full moon?");
    const group = await screen.findByTestId("chat-sources-web");
    const link = within(group).getByRole("link", { name: "Moon calendar", hidden: true });
    expect(link).toHaveAttribute("href", "https://example.org/moon");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer nofollow");
    const steps = await screen.findByTestId("answer-steps");
    expect(steps).toHaveTextContent('Searched the web for "next full moon": 2 used');
  });

  it("a saved answer's web refs come back as the same links", async () => {
    const core = new FakeChatCore();
    core.addChat(CHAT_A, {
      messages: [
        savedMessage(1, "user", "When is the next full moon?"),
        savedMessage(2, "assistant", "Tuesday.", {
          steps: [WEB_STEP],
          model: "ollama-mistral",
          source_refs: [{ kind: "web", url: "https://example.org/moon", title: "Moon calendar" } as never],
        }),
      ],
    });
    renderChat(buildClient({ core }), `/chat/${CHAT_A}`);
    await screen.findByText("Tuesday.");
    const link = await screen.findByRole("link", { name: "Moon calendar", hidden: true });
    expect(link).toHaveAttribute("href", "https://example.org/moon");
  });
});

describe("help copy", () => {
  it("the Web search page's about text names the level that rules it out exactly as Settings → Privacy does", () => {
    expect(help.webSearch.about).toContain(`every level above ${privacyWords("local_only")} does`);
  });
});
