// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1127 — asking an online model with names and numbers hidden, through the real ChatPage.
// What this proves: nothing is sent before Send; the text on screen is the text that is sent;
// a model that may only be asked this way is never asked directly, whatever the way in; and a
// question, its files and the answer from home are never lost. What Core hides and what stays
// home is Core's work (`orchestrator/tests/test_cleaned_question.py`); `FakeCleanedCore` only
// plays it.

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear } from "idb-keyval";
import { Route, Routes, useNavigate } from "react-router-dom";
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
const OTHER = "22222222-2222-4222-8222-222222222222";
const LOCAL: ChatRoute = { path: "local", auto: true, model: "llama", reasons: [], kept_local_sent: false };
const model = (id: string, label: string, over: object) => ({ id, label, is_local: false, enabled: true, provider: "x", accepts_images: true, ...over });
const AUTO = model("auto", "Auto", { provider: "lumogis" });
const LLAMA = model("llama", "Llama", { is_local: true });
const CLAUDE = model("claude", "Claude", { enabled: false, disabled_reason: "privacy_mode" });

interface World {
  chats: FakeChatCore;
  cleaned: FakeCleanedCore;
  models: Record<string, unknown>;
  projects: Array<Record<string, unknown>>;
  shell: Record<string, unknown> | null;
}

let w: World;
beforeEach(async () => {
  seedSignedInDevice("u1");
  globalThis.sessionStorage.clear();
  setLastOpenConversationId(null);
  await clear();
  const chats = new FakeChatCore();
  chats.answer = { chunks: ["From home."], route: LOCAL, model: "llama" };
  w = {
    chats,
    cleaned: new FakeCleanedCore(chats),
    models: { models: [AUTO, LLAMA, CLAUDE], default_model_id: "auto", auto_can_go_online: false, cleaned_models: ["claude"] },
    projects: [],
    shell: null,
  };
});

async function api(input: RequestInfo, init?: RequestInit): Promise<Response> {
  const url = new URL(String(input), "http://x");
  const path = url.pathname;
  if (path.includes("/auth/refresh"))
    return json(200, { access_token: "a", token_type: "bearer", expires_in: 900, user: { id: "u1", email: "a@b.c", role: "user" } });
  if (path.includes("/auth/me")) return json(200, { id: "u1", email: "a@b.c", role: "user" });
  if (path === "/api/v1/models") return json(200, w.models);
  if (path === "/api/v1/documents") return json(200, { documents: [] });
  if (path === "/api/v1/me/shell" && w.shell !== null) return json(200, w.shell);
  if (path === "/api/v1/projects") return json(200, { projects: w.projects });
  if (path.includes("/me/privacy-mode"))
    return json(200, {
      instance: { privacy_mode: "allow_cleaned", privacy_effective: "allow_cleaned" },
      user_restriction: "inherit",
      privacy_effective: "allow_cleaned",
      choices: ["local_only", "allow_lookups", "allow_cleaned"],
      health_online: false,
    });
  if (path.endsWith("/chat/followups")) return json(200, { suggestions: ["And tomorrow?"], skipped: null });
  const answered = (await w.cleaned.handle(url, init)) ?? w.chats.handle(url, init);
  if (answered !== undefined) return answered;
  return json(404, { detail: "not here" });
}

function Elsewhere(): JSX.Element {
  const navigate = useNavigate();
  return <button onClick={() => void navigate(`/chat/${OTHER}`)}>Other chat</button>;
}

function open(path = "/chat", state?: unknown) {
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: vi.fn(api) as unknown as typeof fetch });
  const user = userEvent.setup();
  const view = renderWithRouter(
    <AuthProvider client={client} tokens={tokens}>
      <SidebarSlotHarness>
        <Routes>
          <Route path="/chat/temporary" element={<ChatPage key="temporary" temporary />} />
          <Route path="/chat/:conversationId?" element={<ChatPage key="saved" />} />
        </Routes>
        <Elsewhere />
      </SidebarSlotHarness>
    </AuthProvider>,
    { initialEntries: [{ pathname: path, state }] },
  );
  return { user, ...view };
}

/** A saved chat whose question about Mia was answered at home. */
function chatFromHome(over: Partial<ChatRoute> = {}): void {
  w.chats.addChat(CHAT, {
    model: "auto",
    messages: [
      savedMessage(1, "user", "Is Mia Kohl home?"),
      savedMessage(2, "assistant", "I don't know.", { model: "llama", route: { ...LOCAL, ...over } }),
    ],
  });
}

const box = (): HTMLTextAreaElement => screen.getByLabelText(/^message$/i);
const panel = (): Promise<HTMLElement> => screen.findByTestId("online-preview");
const sendButton = (p: HTMLElement): Promise<HTMLElement> => within(p).findByRole("button", { name: "Send to Claude" });
const exact = (p: HTMLElement): string => within(p).getByTestId("exact-text").textContent ?? "";

async function pickClaude(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  const select = await screen.findByRole("combobox", { name: "Model" });
  await waitFor(() => expect(within(select).getByRole("option", { name: "Claude", hidden: true })).toBeTruthy());
  await user.selectOptions(select, "claude");
}

async function type(user: ReturnType<typeof userEvent.setup>, text: string): Promise<void> {
  await user.type(box(), text);
  await user.click(screen.getByRole("button", { name: /^send/i }));
}

describe("Ask online under an answer from home", () => {
  it("sends nothing before Send, then exactly the text on screen, and shows the real name again", async () => {
    chatFromHome();
    const { user } = open(`/chat/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Ask online" }));
    const p = await panel();
    await waitFor(() => expect(document.activeElement).toBe(p)); // not on the help link
    await sendButton(p);
    expect(w.cleaned.calls).toEqual([
      {
        step: "prepare",
        id: "",
        body: { model: "auto", question_message_id: savedMessage(1, "user", "").message_id, conversation_id: CHAT },
      },
    ]);
    expect(w.cleaned.recorder).toEqual([]);
    expect(within(p).getByTestId("part-question").textContent).toBe("Is [PERSON_1] home?");
    expect(within(p).getByTestId("hidden-count").textContent).toBe("Hidden (1)");
    const seen = exact(p);

    await user.click(await sendButton(p));
    expect((await screen.findAllByText("Mia Kohl is home."))[0]).toBeTruthy();
    expect(w.cleaned.recorder).toEqual([seen]);
    expect(w.cleaned.steps()).toEqual(["prepare", "send"]); // sent, not cancelled as well
    expect(w.chats.chatBodies).toEqual([]);
    expect(w.chats.replaced).toHaveLength(1);
    expect(screen.queryByTestId("online-preview")).toBeNull();
    expect(screen.getByTestId("answer-line").textContent).toBe("Online, 1 item hidden");
  });

  it("Cancel keeps the answer from home and gives the preview back", async () => {
    chatFromHome();
    const { user } = open(`/chat/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Ask online" }));
    await sendButton(await panel());
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("online-preview")).toBeNull());
    expect(screen.getByText("I don't know.")).toBeTruthy();
    expect(w.cleaned.steps()).toEqual(["prepare", "cancel"]);
  });

  it("closed while it is prepared: the late preview is not shown", async () => {
    chatFromHome();
    let release = (): void => {};
    w.cleaned.gate = new Promise((r) => (release = r));
    const { user } = open(`/chat/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Ask online" }));
    const p = await panel();
    expect(within(p).getByRole("status").textContent).toContain("Hiding names and numbers");
    await user.click(within(p).getByRole("button", { name: "Cancel" }));
    release();
    await waitFor(() => expect(w.cleaned.steps()).toEqual(["prepare", "cancel"]));
    expect(screen.queryByTestId("online-preview")).toBeNull();
    expect(w.cleaned.recorder).toEqual([]);
  });

  it("another chat takes the panel away", async () => {
    chatFromHome();
    w.chats.addChat(OTHER, { messages: [savedMessage(5, "user", "Other question")] });
    const { user } = open(`/chat/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Ask online" }));
    await sendButton(await panel());
    act(() => screen.getByText("Other chat").click()); // outside the modal, as Back would be
    await waitFor(() => expect(screen.queryByTestId("online-preview")).toBeNull());
    await waitFor(() => expect(w.cleaned.steps()).toEqual(["prepare", "cancel"]));
  });

  it("is not offered when nothing may go online, and stays as it was at Online AI allowed", async () => {
    chatFromHome();
    w.models = { ...w.models, cleaned_models: [] };
    const first = open(`/chat/${CHAT}`);
    await screen.findByText("I don't know.");
    expect(screen.queryByRole("button", { name: "Ask online" })).toBeNull();
    first.unmount();

    // The list is filled at this level too, but the models may be asked directly.
    w.models = { models: [AUTO, LLAMA, { ...CLAUDE, enabled: true }], auto_can_go_online: true, cleaned_models: ["claude"] };
    const { user } = open(`/chat/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Ask online" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(1));
    expect(w.chats.chatBodies[0]).toMatchObject({ model: "auto", route_hint: "cloud" });
    expect(w.cleaned.calls).toEqual([]);
  });

  it("Regenerate under an online answer opens the panel again, also after a reload", async () => {
    chatFromHome({ path: "cleaned", auto: false, model: "claude", hidden_items: 1 });
    const { user } = open(`/chat/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Regenerate" }));
    await sendButton(await panel());
    expect(w.cleaned.calls[0]!.body.model).toBe("claude");
    expect(w.chats.chatBodies).toEqual([]);
  });

  it("Regenerate with a home model picked answers at home", async () => {
    chatFromHome({ path: "cleaned", auto: false, model: "claude", hidden_items: 1 });
    const { user } = open(`/chat/${CHAT}`);
    await user.selectOptions(await screen.findByRole("combobox", { name: "Model" }), "llama");
    await user.click(await screen.findByRole("button", { name: "Regenerate" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(1));
    expect(w.chats.chatBodies[0]!.model).toBe("llama");
    expect(w.chats.chatBodies[0]).not.toHaveProperty("stay_home");
    expect(w.cleaned.calls).toEqual([]);
  });

  it("asked again but it stays home now: an online answer can be made at home, an answer from home stays", async () => {
    chatFromHome({ path: "cleaned", auto: false, model: "claude", hidden_items: 1 });
    w.cleaned.reason = "cleaner_off";
    const first = open(`/chat/${CHAT}`);
    await first.user.click(await screen.findByRole("button", { name: "Regenerate" }));
    await first.user.click(await screen.findByRole("button", { name: "Answer at home" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(1));
    expect(w.chats.chatBodies[0]).toMatchObject({ model: "auto", replaces_message_id: savedMessage(1, "user", "").message_id, stay_home: true });
    first.unmount();

    chatFromHome();
    const { user } = open(`/chat/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Ask online" }));
    await screen.findByTestId("stays-home");
    expect(screen.queryByRole("button", { name: "Answer at home" })).toBeNull();
  });

  it("Regenerate after another tab asked: says so, opens no panel and sends nothing", async () => {
    chatFromHome({ path: "cleaned", auto: false, model: "claude", hidden_items: 1 });
    w.cleaned.reason = "cleaner_off";
    const { user } = open(`/chat/${CHAT}`);
    const again = await screen.findByRole("button", { name: "Regenerate" });
    w.chats.chats.get(CHAT)!.messages.push(
      savedMessage(3, "user", "Email Mia"),
      savedMessage(4, "assistant", "Sent.", {
        model: "llama",
        route: LOCAL,
        steps: [{ kind: "tool", label: "Sent an email", write: true, ran: true }],
      }),
    );
    await user.click(again);
    expect(await screen.findByText(/changed on another device/)).toBeTruthy();
    expect(screen.queryByTestId("online-preview")).toBeNull();
    expect(w.cleaned.calls).toEqual([]);
    expect(w.chats.chatBodies).toEqual([]);
  });

  it("a chat that moved on is not overwritten: the answer from home stays", async () => {
    chatFromHome();
    const { user } = open(`/chat/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Ask online" }));
    const send = await sendButton(await panel());
    w.cleaned.refuse = { step: "send", status: 409, error: "stale_history" };
    await user.click(send);
    expect(await screen.findByText(/changed on another device/)).toBeTruthy();
    expect(screen.getByText("I don't know.")).toBeTruthy();
  });
});

const NEW_STARTS = "A new preview starts without the words you hid and the parts you left out.";
const TOO_OLD = `This text was prepared too long ago. Nothing was sent. ${NEW_STARTS}`;

describe("changing the text", () => {
  async function opened(earlier = "Mia Kohl moved to Oslo") {
    w.cleaned.hidden = [["Mia Kohl", "PERSON"], ["AB123456", "ID_NUMBER"]];
    w.cleaned.locked.add("AB123456");
    w.cleaned.extra = [
      { id: "earlier-1", kind: "earlier", role: "user", source: null, text: earlier },
      { id: "extract-1", kind: "extract", role: "user", source: "gas-bill.pdf", text: "Gas for Mia Kohl, AB123456" },
    ];
    w.cleaned.leftOut = [{ kind: "extract", reason: "money_paper", source: "payslip.pdf" }];
    chatFromHome();
    const view = open(`/chat/${CHAT}`);
    await view.user.click(await screen.findByRole("button", { name: "Ask online" }));
    const p = await panel();
    await sendButton(p);
    return { ...view, p };
  }

  it("shows what is behind each label, what always stays home and what was left out", async () => {
    const { p } = await opened();
    expect(within(p).getAllByTestId("hidden-item").map((x) => x.textContent)).toEqual([
      "Mia Kohl is [PERSON_1]Show",
      "AB123456 is [ID_NUMBER_1]Always stays home",
    ]);
    expect(within(p).queryByRole("button", { name: /AB123456/ })).toBeNull();
    expect(within(p).getByTestId("left-out").textContent).toBe("payslip.pdf stays home: it looks like a payslip, bank or tax paper.");
  });

  it("a tap on a label shows it, a tap on a word hides it, and the last text is the one sent", async () => {
    const { user, p } = await opened();
    await user.click(within(p).getAllByRole("button", { name: "[PERSON_1] stands for Mia Kohl. Show it" })[0]!);
    await waitFor(() => expect(within(p).getByTestId("part-question").textContent).toBe("Is Mia Kohl home?"));
    expect(within(p).getByTestId("preview-said").textContent).toBe("Mia Kohl will be sent. Now 1 item hidden.");
    await user.click(within(within(p).getByTestId("part-earlier-1")).getByText("Oslo"));
    await waitFor(() => expect(within(p).getByTestId("part-earlier-1").textContent).toContain("[HIDDEN_1]"));
    expect(w.cleaned.calls.filter((c) => c.step === "change").map((c) => c.body)).toEqual([
      { show: ["[PERSON_1]"], hide: [], remove: [] },
      { show: ["[PERSON_1]"], hide: ["Oslo"], remove: [] },
    ]);
    // A tap on a word of the shown name hides the name again.
    await user.click(within(within(p).getByTestId("part-question")).getByText("Kohl"));
    await waitFor(() => expect(within(p).getByTestId("part-question").textContent).toBe("Is [PERSON_1] home?"));
    const seen = exact(p);
    await user.click(await sendButton(p));
    await waitFor(() => expect(w.cleaned.recorder).toEqual([seen]));
    expect(seen).not.toMatch(/Mia|Oslo|AB123456/);
  });

  it("leaves a document or the earlier messages out, and puts them back", async () => {
    const { user, p } = await opened();
    await user.click(within(p).getByRole("button", { name: "Leave out: From gas-bill.pdf" }));
    const back = await within(p).findByRole("button", { name: "Put back: From gas-bill.pdf" });
    expect(exact(p)).not.toContain("Gas for");
    await user.click(within(p).getByRole("button", { name: "Leave out: Earlier in this chat" }));
    await within(p).findByRole("button", { name: "Put back: Earlier in this chat" });
    expect(exact(p)).toBe("Is [PERSON_1] home?");
    await user.click(back);
    await waitFor(() => expect(exact(p)).toContain("Gas for"));
  });

  it("works by keyboard alone", async () => {
    const { user, p } = await opened();
    within(p).getAllByRole("button", { name: /Show it/ })[0]!.focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(exact(p)).toContain("Mia Kohl"));
    // The pressed label is gone; the focus is still inside the panel.
    await waitFor(() => expect(p.contains(document.activeElement)).toBe(true));
    await user.type(within(p).getByLabelText("Hide another word"), "Oslo{Enter}");
    await waitFor(() => expect(exact(p)).not.toContain("Oslo"));
    expect((within(p).getByLabelText("Hide another word") as HTMLInputElement).value).toBe("");
  });

  it("a word that is typed but not hidden yet holds Send back", async () => {
    const { user, p } = await opened();
    await user.type(within(p).getByLabelText("Hide another word"), "Oslo");
    expect(await sendButton(p)).toBeDisabled();
    expect(within(p).getByText("Press Hide, or clear the box, before you send.")).toBeTruthy();
    await user.click(within(p).getByRole("button", { name: "Hide" }));
    await waitFor(() => expect(exact(p)).not.toContain("Oslo"));
    expect(await sendButton(p)).toBeEnabled();
  });

  /** Core keeps every change waiting until the test lets the oldest one go. */
  function holdChanges() {
    const held: Array<() => void> = [];
    const real = w.cleaned.handle.bind(w.cleaned);
    vi.spyOn(w.cleaned, "handle").mockImplementation(async (url, init) => {
      if (/\/chat\/cleaned\/d\d+$/.test(url.pathname) && init?.method !== "DELETE") await new Promise<void>((r) => held.push(r));
      return real(url, init);
    });
    return async (): Promise<void> => {
      await waitFor(() => expect(held.length).toBeGreaterThan(0));
      await act(async () => held.shift()!());
    };
  }
  const changes = (): unknown[] => w.cleaned.calls.filter((c) => c.step === "change").map((c) => c.body);
  const earlierWord = (p: HTMLElement, word: string): HTMLElement => within(within(p).getByTestId("part-earlier-1")).getByText(word);
  const field = (p: HTMLElement): HTMLInputElement => within(p).getByLabelText("Hide another word") as HTMLInputElement;

  it("the same word typed in other case during the change leaves no word in the box", async () => {
    const { user, p } = await opened();
    const release = holdChanges();
    await user.click(earlierWord(p, "Oslo"));
    await user.type(field(p), "oslo{Enter}");
    await release();
    await waitFor(async () => expect(await sendButton(p)).toBeEnabled());
    expect(field(p).value).toBe("");
    expect(changes()).toHaveLength(1);
  });

  it("a word typed while another is being hidden stays in the box and holds Send back", async () => {
    const { user, p } = await opened("Mia Kohl moved from Bergen to Oslo");
    const release = holdChanges();
    await user.type(field(p), "Oslo{Enter}");
    await user.clear(field(p));
    await user.type(field(p), "Bergen");
    await release();
    await waitFor(() => expect(exact(p)).not.toContain("Oslo"));
    expect(field(p).value).toBe("Bergen");
    expect(await sendButton(p)).toBeDisabled();
    await user.click(within(p).getByRole("button", { name: "Hide" }));
    await release();
    await waitFor(() => expect(exact(p)).not.toContain("Bergen"));
    expect(field(p).value).toBe("");
    expect(await sendButton(p)).toBeEnabled();
  });

  it("a second tap during a change is kept, and Send waits for both", async () => {
    const { user, p } = await opened();
    const release = holdChanges();
    await user.click(earlierWord(p, "Oslo"));
    await user.click(earlierWord(p, "moved"));
    const send = await sendButton(p);
    expect(send).toBeDisabled();
    // Showing is not kept: it would take the turn of a kept press.
    await user.click(within(p).getByRole("button", { name: "Show Mia Kohl" }));
    // Not even for the one drawing between two changes.
    let freed = 0;
    const watch = new MutationObserver((records) => (freed += records.filter((r) => r.oldValue !== null).length));
    watch.observe(send, { attributeFilter: ["disabled"], attributeOldValue: true });
    await release();
    await waitFor(() => expect(exact(p)).not.toContain("Oslo"));
    expect(send).toBeDisabled();
    expect(freed).toBe(0);
    watch.disconnect();
    await release();
    await waitFor(() => expect(send).toBeEnabled());
    expect(exact(p)).not.toMatch(/Oslo|moved|Mia/);
    expect(changes()).toEqual([
      { show: [], hide: ["Oslo"], remove: [] },
      { show: [], hide: ["Oslo", "moved"], remove: [] },
    ]);
  });

  it("two taps before the screen is drawn again both reach Core", async () => {
    const { p } = await opened();
    act(() => {
      fireEvent.click(earlierWord(p, "Oslo"));
      fireEvent.click(earlierWord(p, "moved"));
    });
    await waitFor(() => expect(exact(p)).not.toMatch(/Oslo|moved/));
    expect(changes()).toHaveLength(2);
  });

  it("a refused tap stays named after the next one worked, and waits in the empty box", async () => {
    const { user, p } = await opened();
    const release = holdChanges();
    await user.click(earlierWord(p, "Oslo"));
    await user.click(earlierWord(p, "moved"));
    w.cleaned.refuse = { step: "change", status: 422, error: "unknown_word" };
    await release();
    await release();
    await waitFor(() => expect(exact(p)).not.toContain("moved"));
    expect(exact(p)).toContain("Oslo");
    expect(within(p).getByRole("alert").textContent).toBe("Couldn't hide Oslo. Check the text before you send.");
    expect(field(p).value).toBe("Oslo");
    expect(await sendButton(p)).toBeDisabled();
  });

  const alerts = (p: HTMLElement): Array<string | null> => within(p).queryAllByRole("alert").map((a) => a.textContent);
  const said = (p: HTMLElement): string | null => within(p).getByTestId("preview-said").textContent;
  /** What would go, without the labels. */
  const readable = (p: HTMLElement): string => exact(p).replace(/\[[A-Z_]+_\d+\]/g, "");

  /** "$500" and a second "500" in one earlier message, every value shown. */
  async function fiveHundred(other: "500 more" | "500 kWh") {
    const view = await opened(`Is $500 right for ${other}?`);
    await view.user.keyboard("{Escape}");
    w.cleaned.hidden = other === "500 kWh" ? [["500kWh", "NUMBER"], ["$500", "AMOUNT"]] : [["$500", "AMOUNT"]];
    w.cleaned.spellings = { "500kWh": ["500 kWh"] };
    await view.user.click(await screen.findByRole("button", { name: "Ask online" }));
    const p = await panel();
    await sendButton(p);
    for (const [value] of w.cleaned.hidden) {
      await view.user.click(within(p).getByRole("button", { name: `Show ${value}` }));
      await within(p).findByRole("button", { name: `Hide ${value} again` });
    }
    w.cleaned.calls = w.cleaned.calls.filter((c) => c.step !== "change");
    const inValue = within(within(p).getByTestId("part-earlier-1")).getAllByText("500")[0]!;
    return { ...view, p, inValue };
  }

  it.each(["500 more", "500 kWh"] as const)("a tapped number is hidden in the shown value and in %s", async (other) => {
    const { user, p, inValue } = await fiveHundred(other);
    const before = said(p);
    const release = holdChanges();
    await user.click(inValue);
    const send = await sendButton(p);
    let freed = 0;
    const watch = new MutationObserver((records) => (freed += records.filter((r) => r.oldValue !== null).length));
    watch.observe(send, { attributeFilter: ["disabled"], attributeOldValue: true });
    await release();
    await waitFor(() => expect(readable(p)).not.toContain("$500"));
    expect(readable(p)).toContain("500");
    expect(said(p)).toBe(before); // not hidden yet
    expect(send).toBeDisabled();
    expect(freed).toBe(0);
    watch.disconnect();
    await release();
    await waitFor(() => expect(send).toBeEnabled());
    expect(readable(p)).not.toContain("500");
    expect(said(p)).toContain("500 is hidden.");
    expect(changes()).toHaveLength(2);
    expect(changes()[1]).toMatchObject({ hide: ["500"] });
    expect(alerts(p)).toEqual([]);
  });

  it("a typed number goes the same way, and leaves the box only once it is hidden", async () => {
    const { user, p } = await fiveHundred("500 kWh");
    const release = holdChanges();
    await user.type(field(p), "500{Enter}");
    await user.click(earlierWord(p, "right"));
    await release();
    await waitFor(() => expect(readable(p)).not.toContain("$500"));
    expect(field(p).value).toBe("500");
    await release();
    await waitFor(() => expect(field(p).value).toBe(""));
    expect(readable(p)).not.toContain("500");
    // The second change for the number went before the press that waited.
    await release();
    await waitFor(async () => expect(await sendButton(p)).toBeEnabled());
    expect(changes().slice(1)).toMatchObject([{ hide: ["500"] }, { hide: ["500", "right"] }]);
  });

  it("a word Core leaves in the text is given up on, not asked for again and again", async () => {
    const { user, p, inValue } = await fiveHundred("500 kWh");
    w.cleaned.stubborn.add("500");
    await user.click(inValue);
    await waitFor(() => expect(alerts(p)).toEqual(["Couldn't hide 500. Check the text before you send."]));
    expect(changes()).toHaveLength(2);
    expect(field(p).value).toBe("500");
    expect(said(p)).not.toContain("500 is hidden");
    expect(await sendButton(p)).toBeDisabled();
  });

  it("a word submitted during a change is kept, once", async () => {
    const { user, p } = await opened();
    const release = holdChanges();
    await user.click(earlierWord(p, "moved"));
    await user.type(field(p), "Oslo{Enter}{Enter}");
    await user.click(within(p).getByRole("button", { name: "Hide" }));
    await release();
    await release();
    await waitFor(() => expect(exact(p)).not.toMatch(/Oslo|moved/));
    expect(field(p).value).toBe("");
    await waitFor(async () => expect(await sendButton(p)).toBeEnabled());
    expect(changes()).toHaveLength(2);
  });

  it("the line about a refused word stays until the word is hidden", async () => {
    const { user, p } = await opened();
    w.cleaned.refuse = { step: "change", status: 422, error: "unknown_word" };
    await user.click(earlierWord(p, "Oslo"));
    const line = "Couldn't hide Oslo. Check the text before you send.";
    await waitFor(() => expect(alerts(p)).toContain(line));
    await user.click(within(p).getByRole("button", { name: "Show Mia Kohl" }));
    await within(p).findByRole("button", { name: "Hide Mia Kohl again" });
    expect(alerts(p)).toEqual([line]);
    await user.click(within(p).getByRole("button", { name: "Hide" }));
    await waitFor(() => expect(exact(p)).not.toContain("Oslo"));
    expect(alerts(p)).toEqual([]);
  });

  it("the line about a refused Leave out or Hide again goes once that is done", async () => {
    const { user, p } = await opened();
    await user.click(within(p).getByRole("button", { name: "Show Mia Kohl" }));
    const again = await within(p).findByRole("button", { name: "Hide Mia Kohl again" });
    const leave = within(p).getByRole("button", { name: "Leave out: From gas-bill.pdf" });
    w.cleaned.refuse = { step: "change", status: 500, error: "boom" };
    await user.click(leave);
    await waitFor(() => expect(alerts(p).join()).toContain('the part "From gas-bill.pdf"'));
    w.cleaned.refuse = { step: "change", status: 500, error: "boom" };
    await user.click(again);
    await waitFor(() => expect(alerts(p).join()).toContain('the part "From gas-bill.pdf", Mia Kohl.'));
    await user.click(leave);
    await within(p).findByRole("button", { name: "Put back: From gas-bill.pdf" });
    expect(alerts(p)).toEqual(["Couldn't hide Mia Kohl. Check the text before you send."]);
    await user.click(again);
    await within(p).findByRole("button", { name: "Show Mia Kohl" });
    expect(alerts(p)).toEqual([]);
  });

  it("a refused tap leaves a box that is in use alone", async () => {
    const { user, p } = await opened();
    const release = holdChanges();
    await user.click(earlierWord(p, "Oslo"));
    await user.type(field(p), "moved");
    w.cleaned.refuse = { step: "change", status: 422, error: "unknown_word" };
    await release();
    await waitFor(() => expect(within(p).getAllByRole("alert").map((a) => a.textContent)).toContain("Couldn't hide Oslo. Check the text before you send."));
    expect(field(p).value).toBe("moved");
  });

  it("Hide again and Leave out pressed during a change are done afterwards", async () => {
    const { user, p } = await opened();
    await user.click(within(p).getByRole("button", { name: "Show Mia Kohl" }));
    await within(p).findByRole("button", { name: "Hide Mia Kohl again" });
    const release = holdChanges();
    await user.click(earlierWord(p, "Oslo"));
    await user.click(within(p).getByRole("button", { name: "Hide Mia Kohl again" }));
    await user.click(within(p).getByRole("button", { name: "Leave out: From gas-bill.pdf" }));
    expect(await sendButton(p)).toBeDisabled();
    await release();
    await release();
    await release();
    await waitFor(async () => expect(await sendButton(p)).toBeEnabled());
    expect(changes().at(-1)).toEqual({ show: [], hide: ["Oslo"], remove: ["extract-1"] });
    expect(exact(p)).not.toMatch(/Oslo|Mia|Gas for/);
  });

  it("forgets the kept taps when the text is too old", async () => {
    const { user, p } = await opened();
    const release = holdChanges();
    await user.click(earlierWord(p, "Oslo"));
    await user.click(earlierWord(p, "moved"));
    w.cleaned.refuse = { step: "change", status: 404, error: "preview_not_found" };
    await release();
    expect((await within(p).findByRole("alert")).textContent).toBe(TOO_OLD);
    await user.click(within(p).getByRole("button", { name: "Try again" }));
    await sendButton(p);
    // The word that was refused still waits in the box; nothing else is sent to the new text.
    expect(field(p).value).toBe("Oslo");
    await user.clear(field(p));
    await waitFor(async () => expect(await sendButton(p)).toBeEnabled());
    expect(changes()).toHaveLength(1);
  });

  /** "500 kWh" or "500 more" in an earlier message, "$500" in a document; every value shown, the message left out. */
  async function leftOutFiveHundred(removed: "It used 500 more" | "It used 500 kWh") {
    const view = await opened();
    await view.user.keyboard("{Escape}");
    w.cleaned.extra = [
      { id: "earlier-1", kind: "earlier", role: "user", source: null, text: removed },
      { id: "extract-1", kind: "extract", role: "user", source: "bill.pdf", text: "Pay $500" },
    ];
    w.cleaned.hidden = removed === "It used 500 kWh" ? [["500 kWh", "NUMBER"], ["$500", "AMOUNT"]] : [["$500", "AMOUNT"]];
    await view.user.click(await screen.findByRole("button", { name: "Ask online" }));
    const p = await panel();
    await sendButton(p);
    for (const [value] of w.cleaned.hidden) {
      await view.user.click(within(p).getByRole("button", { name: `Show ${value}` }));
      await within(p).findByRole("button", { name: `Hide ${value} again` });
    }
    await view.user.click(within(p).getByRole("button", { name: "Leave out: Earlier in this chat" }));
    await within(p).findByRole("button", { name: "Put back: Earlier in this chat" });
    return { ...view, p };
  }

  it.each(["It used 500 more", "It used 500 kWh"] as const)("a part left out counts too: %s comes back hidden", async (removed) => {
    const { user, p } = await leftOutFiveHundred(removed);
    await user.type(field(p), "500{Enter}");
    await waitFor(() => expect(field(p).value).toBe(""));
    expect(changes().at(-1)).toMatchObject({ hide: ["500"], remove: ["earlier-1"] });
    await user.click(within(p).getByRole("button", { name: "Put back: Earlier in this chat" }));
    await within(p).findByRole("button", { name: "Leave out: Earlier in this chat" });
    expect(readable(p)).not.toContain("500");
    expect(alerts(p)).toEqual([]);
  });

  it("a word that also stands with other signs stays home: Core's reason is shown and the word waits", async () => {
    const { user, p } = await opened("Meet at 10:30, not 10.30");
    const seen = exact(p);
    await user.click(earlierWord(p, "10:30"));
    await waitFor(() =>
      expect(alerts(p)).toEqual([
        "Lumogis couldn't make sure that everything is hidden, so this stays home.",
        "Couldn't hide 10:30. Check the text before you send.",
      ]),
    );
    expect(exact(p)).toBe(seen);
    expect(field(p).value).toBe("10:30");
    expect(await sendButton(p)).toBeDisabled();
    await user.clear(field(p));
    expect(await sendButton(p)).toBeEnabled();
    expect(changes()).toHaveLength(1);
  });

  it("two passages of one document: the second worked, the first is still named, once", async () => {
    const { user } = await opened();
    await user.keyboard("{Escape}");
    w.cleaned.extra = [1, 2].map((n) => ({ id: `extract-${n}`, kind: "extract", role: "user", source: "gas-bill.pdf", text: `Passage ${n}` }));
    await user.click(await screen.findByRole("button", { name: "Ask online" }));
    const again = await panel();
    await sendButton(again);
    const leave = (): HTMLElement[] => within(again).getAllByRole("button", { name: "Leave out: From gas-bill.pdf" });
    const line = `Couldn't hide the part "From gas-bill.pdf". Check the text before you send.`;
    for (const at of [0, 1]) {
      w.cleaned.refuse = { step: "change", status: 500, error: "boom" };
      await user.click(leave()[at]!);
      await waitFor(() => expect(changes()).toHaveLength(at + 1));
    }
    await waitFor(() => expect(alerts(again)).toContain(line));
    await user.click(leave()[1]!);
    await within(again).findByRole("button", { name: "Put back: From gas-bill.pdf" });
    expect(alerts(again)).toEqual([line]);
  });

  it("a refused tap goes into the box once the box is empty again, but only once", async () => {
    const { user, p } = await opened("Mia Kohl moved from Bergen to Oslo");
    const release = holdChanges();
    await user.click(earlierWord(p, "Oslo"));
    await user.type(field(p), "moved");
    w.cleaned.refuse = { step: "change", status: 422, error: "unknown_word" };
    await release();
    expect(field(p).value).toBe("moved");
    await user.click(within(p).getByRole("button", { name: "Hide" }));
    await release();
    await waitFor(() => expect(field(p).value).toBe("Oslo"));
    expect(await sendButton(p)).toBeDisabled();
    // The member clears it: their decision.
    await user.clear(field(p));
    await user.type(field(p), "Bergen{Enter}");
    await release();
    await waitFor(() => expect(exact(p)).not.toContain("Bergen"));
    expect(field(p).value).toBe("");
    expect(await sendButton(p)).toBeEnabled();
  });

  it.each(["a word", "a part"])("a text too old at a change says that a new one starts without %s", async (what) => {
    const { user, p } = await opened();
    if (what === "a word") await user.click(earlierWord(p, "Oslo"));
    else await user.click(within(p).getByRole("button", { name: "Leave out: From gas-bill.pdf" }));
    await waitFor(() => expect(exact(p)).not.toContain(what === "a word" ? "Oslo" : "Gas for"));
    w.cleaned.refuse = { step: "change", status: 404, error: "preview_not_found" };
    await user.click(within(p).getByRole("button", { name: "Show Mia Kohl" }));
    expect((await within(p).findByRole("alert")).textContent).toBe(TOO_OLD);
  });

  it("without a connection Send waits", async () => {
    const { p } = await opened();
    const line = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    act(() => void window.dispatchEvent(new Event("offline")));
    expect(await within(p).findByText(/No connection/)).toBeTruthy();
    expect(await sendButton(p)).toBeDisabled();
    line.mockRestore();
    act(() => void window.dispatchEvent(new Event("online")));
    expect(await sendButton(p)).toBeEnabled();
  });

  it("a refused change keeps the text and says so; a text that is too old can't be sent", async () => {
    const { user, p } = await opened();
    const seen = exact(p);
    await user.type(within(p).getByLabelText("Hide another word"), "Bergen{Enter}");
    expect((await within(p).findByRole("alert")).textContent).toBe("Lumogis couldn't find that word in the text.");
    expect(exact(p)).toBe(seen);
    w.cleaned.refuse = { step: "change", status: 404, error: "preview_not_found" };
    await user.click(within(p).getByRole("button", { name: "Show Mia Kohl" }));
    expect((await within(p).findByRole("alert")).textContent).toContain("too long ago");
    expect(within(p).queryByRole("button", { name: /Send to/ })).toBeNull();
    await user.click(within(p).getByRole("button", { name: "Try again" }));
    await sendButton(p);
  });
});

describe("an online model picked by hand", () => {
  it("offers it in its own words, and a new chat never starts on it", async () => {
    w.models = { ...w.models, default_model_id: "claude" };
    const { user } = open();
    const select = (await screen.findByRole("combobox", { name: "Model" })) as HTMLSelectElement;
    expect(select.value).toBe("auto");
    expect(within(select).getByRole("group", { name: "Online, names and numbers hidden", hidden: true })).toBeTruthy();
    await pickClaude(user);
    expect(select.value).toBe("claude"); // not moved off
    expect(screen.getByText("Online, you check each question before it is sent")).toBeTruthy();
    expect(screen.queryByTestId("privacy-blocked-hint")).toBeNull();
  });

  it("a typed question opens the panel, stays in the box until Send, and the new chat is saved", async () => {
    const { user } = open();
    await pickClaude(user);
    await type(user, "Is Mia Kohl home?");
    const p = await panel();
    const send = await sendButton(p);
    expect(box().value).toBe("Is Mia Kohl home?");
    expect(w.chats.chatBodies).toEqual([]);
    const chat = String(w.cleaned.calls[0]!.body.conversation_id);
    await user.click(send);
    expect((await screen.findAllByText("Mia Kohl is home."))[0]).toBeTruthy();
    expect(box().value).toBe("");
    expect(w.chats.chats.get(chat)!.messages.map((m) => m.content)).toEqual(["Is Mia Kohl home?", "Mia Kohl is home."]);
  });

  it("is never asked directly: Continue, an edit and a suggestion go to Auto", async () => {
    w.chats.addChat(CHAT, {
      messages: [
        savedMessage(1, "user", "Hello"),
        savedMessage(2, "assistant", "Half an answer", { model: "llama", route: LOCAL, cut_off: true }),
      ],
    });
    const { user } = open(`/chat/${CHAT}`);
    await pickClaude(user);
    await user.click(await screen.findByRole("button", { name: "Continue" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(1));
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Edit" }).length).toBeGreaterThan(1));
    await user.click(screen.getAllByRole("button", { name: "Edit" }).at(-1)!);
    const edit = await screen.findByRole("textbox", { name: "Edit your question" });
    await user.type(edit, " again");
    await user.click(within(edit.parentElement!).getByRole("button", { name: "Send" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(2));
    await user.click(await screen.findByRole("button", { name: "And tomorrow?" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(3));
    await user.click((await screen.findAllByRole("button", { name: "Regenerate" })).at(-1)!);
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(4));
    expect(w.chats.chatBodies.map((b) => b.model)).toEqual(["auto", "auto", "auto", "auto"]);
    expect(w.cleaned.calls).toEqual([]);
  });

  it("a question that stays home says why and is answered at home on request", async () => {
    w.cleaned.reason = "health";
    const { user } = open();
    await pickClaude(user);
    await type(user, "What helps against Mia's cough?");
    const p = await panel();
    expect((await within(p).findByTestId("stays-home")).textContent).toContain("health question, so it stays home");
    await user.click(within(p).getByRole("button", { name: "Answer at home" }));
    expect((await screen.findAllByText("From home."))[0]).toBeTruthy();
    expect(w.chats.chatBodies[0]).toMatchObject({ model: "auto", stay_home: true });
    expect(box().value).toBe("");
  });

  it("Retry of a question answered at home that Core never saved still stays home", async () => {
    w.cleaned.reason = "health";
    const real = w.chats.handle.bind(w.chats);
    const refused: Array<Record<string, unknown>> = [];
    vi.spyOn(w.chats, "handle").mockImplementation((url, init) => {
      if (url.pathname !== "/api/v1/chat/completions" || refused.length > 0) return real(url, init);
      refused.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      return json(503, { detail: { error: "conversation_store_unavailable" } });
    });
    const { user } = open();
    await pickClaude(user);
    await type(user, "What helps against Mia's cough?");
    await user.click(await screen.findByRole("button", { name: "Answer at home" }));
    await screen.findByText("Not sent");
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(1));
    expect(refused[0]).toMatchObject({ stay_home: true });
    expect(w.chats.chatBodies[0]).toMatchObject({ user_message_id: refused[0]!.user_message_id, stay_home: true });
  });

  it("with web search on, a question that stays home is not searched on the web either", async () => {
    w.shell = {
      email_connected: false, can_act: false, pending_approvals: 0, voice_available: false, online_ai_allowed: false,
      knowledge_graph_on: false, web_search_available: true, calendar_on: false, feeds_on: false,
      paperless_on: false, mailbox_count: 0, account_label: null,
    };
    w.cleaned.reason = "health";
    const { user } = open();
    await pickClaude(user);
    await user.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    await user.click(await screen.findByRole("menuitemcheckbox", { name: /Search the web/ }));
    await screen.findByTestId("composer-web-search-pill");
    await type(user, "What helps against Mia's cough?");
    await user.click(await screen.findByRole("button", { name: "Answer at home" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(1));
    expect(w.chats.chatBodies[0]).not.toHaveProperty("web_search");
  });

  it("a searched online answer asked again at home is not searched on the web", async () => {
    w.shell = {
      email_connected: false, can_act: false, pending_approvals: 0, voice_available: false, online_ai_allowed: false,
      knowledge_graph_on: false, web_search_available: true, calendar_on: false, feeds_on: false,
      paperless_on: false, mailbox_count: 0, account_label: null,
    };
    w.chats.addChat(CHAT, {
      model: "auto",
      messages: [
        savedMessage(1, "user", "When is the next full moon?"),
        savedMessage(2, "assistant", "Tuesday.", {
          route: { ...LOCAL, path: "cleaned", auto: false, model: "claude" },
          steps: [{ kind: "web", label: "Searched the web" }],
        }),
      ],
    });
    w.cleaned.reason = "cleaner_off";
    const { user } = open(`/chat/${CHAT}`);
    await screen.findByText("Tuesday.");
    await user.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    await user.click(await screen.findByRole("menuitemcheckbox", { name: /Search the web/ }));
    await screen.findByTestId("composer-web-search-pill");
    await user.click(screen.getByRole("button", { name: "Regenerate" }));
    await user.click(await screen.findByRole("button", { name: "Answer at home" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(1));
    expect(w.chats.chatBodies[0]).toMatchObject({ stay_home: true });
    expect(w.chats.chatBodies[0]).not.toHaveProperty("web_search");
  });

  it("switched off since: the panel says so and the picker stops offering it", async () => {
    const { user } = open();
    await pickClaude(user);
    w.cleaned.refuse = { step: "prepare", status: 404, error: "not_found" };
    w.models = { ...w.models, cleaned_models: [] };
    await type(user, "Is Mia Kohl home?");
    const p = await panel();
    await within(p).findByRole("alert");
    await user.keyboard("{Escape}");
    const select = screen.getByRole("combobox", { name: "Model" });
    await waitFor(() => expect(select).toHaveValue("auto"));
    expect(within(select).queryByRole("group", { name: "Online, names and numbers hidden" })).toBeNull();
    expect(box().value).toBe("Is Mia Kohl home?");
  });

  it("a refused send puts the question back and says that nothing went online", async () => {
    const { user } = open();
    await pickClaude(user);
    await type(user, "Is Mia Kohl home?");
    const send = await sendButton(await panel());
    w.cleaned.refuse = { step: "send", status: 409, error: "cleaned_text_changed" };
    await user.click(send);
    expect(await screen.findByText(/Nothing went online/)).toBeTruthy();
    await waitFor(() => expect(box().value).toBe("Is Mia Kohl home?"));
    expect(screen.queryByText("Not sent")).toBeNull();
    expect(w.chats.chatBodies).toEqual([]);
  });

  it.each([
    [404, "preview_not_found", TOO_OLD],
    [409, "cleaned_text_changed", `The text could not be sent. Nothing went online. Try again. ${NEW_STARTS}`],
  ])("a send refused with %s says what a new preview starts without", async (status, error, line) => {
    const { user } = open();
    await pickClaude(user);
    await type(user, "Is Mia Kohl home?");
    const send = await sendButton(await panel());
    w.cleaned.refuse = { step: "send", status, error };
    await user.click(send);
    expect(await screen.findByText(line, { exact: false })).toBeTruthy();
  });

  it("the first question of a continued chat stays home, so its summary is not lost", async () => {
    w.chats.addChat(CHAT, { summary: "Earlier talk", messages: [] });
    w.chats.continueSeed = [{ role: "system", content: "Earlier talk" }];
    const { user } = open(`/chat/${CHAT}`);
    await pickClaude(user);
    await waitFor(() => expect(w.chats.continues).toHaveLength(1));
    await type(user, "Go on");
    expect((await screen.findByTestId("stays-home")).textContent).toContain("continues an earlier one");
    expect(w.cleaned.calls).toEqual([]);
  });

  it("a new chat in a project is filed there", async () => {
    w.projects = [{ project_id: "p1", name: "House", is_owner: true }];
    const { user } = open("/chat", { newChat: true, projectId: "p1" });
    await pickClaude(user);
    await type(user, "Is Mia Kohl home?");
    await user.click(await sendButton(await panel()));
    await waitFor(() => expect(w.chats.legacy.map((x) => x.body)).toEqual([{ project_id: "p1" }]));
  });

  it("a temporary chat sends its turns and one id, and marks the answer", async () => {
    const { user } = open("/chat/temporary");
    await pickClaude(user);
    await type(user, "Is Mia Kohl home?");
    await user.click(await sendButton(await panel()));
    expect((await screen.findAllByText("Mia Kohl is home."))[0]).toBeTruthy();
    expect(screen.getByTestId("answer-line").textContent).toBe("Online, 1 item hidden");
    expect(screen.queryByRole("button", { name: "See what was sent" })).toBeNull();
    await type(user, "And now?");
    await sendButton(await panel());
    const [first, second] = w.cleaned.calls.filter((c) => c.step === "prepare").map((c) => c.body);
    expect(first).toEqual({ model: "claude", question: "Is Mia Kohl home?", history: [], temporary_chat_id: first!.temporary_chat_id });
    expect(second!.temporary_chat_id).toBe(first!.temporary_chat_id);
    expect(second!.history).toEqual([
      { role: "user", content: "Is Mia Kohl home?" },
      { role: "assistant", content: "Mia Kohl is home." },
    ]);
    await user.keyboard("{Escape}");
    await user.click(await screen.findByRole("button", { name: "Regenerate" }));
    await waitFor(() => expect(w.chats.chatBodies).toHaveLength(1));
    expect(w.chats.chatBodies[0]!.model).toBe("auto");
  });
});

describe("a model used through a subscription (LUM-1128)", () => {
  const said = /is used through a subscription.*can include the account's email address/;
  const saidLater = /was used through a subscription.*could include the account's email address/;

  it.each([true, false])("subscription %s: says so before Send and in See what was sent", async (subscription) => {
    w.models = { ...w.models, models: [AUTO, LLAMA, { ...CLAUDE, subscription }] };
    chatFromHome();
    const { user } = open(`/chat/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Ask online" }));
    const p = await panel();
    const send = await sendButton(p);
    expect(within(p).queryByText(said) !== null).toBe(subscription);
    await user.click(send);
    await user.click(await screen.findByRole("button", { name: "See what was sent" }));
    const d = await screen.findByTestId("sent-text");
    await within(d).findByTestId("sent-text-body");
    expect(within(d).queryByText(saidLater) !== null).toBe(subscription);
  });
});

describe("See what was sent", () => {
  it("shows the exact text again after a reload", async () => {
    chatFromHome();
    const first = open(`/chat/${CHAT}`);
    await first.user.click(await screen.findByRole("button", { name: "Ask online" }));
    await first.user.click(await sendButton(await panel()));
    await screen.findByRole("button", { name: "See what was sent" });
    first.unmount();

    const { user } = open(`/chat/${CHAT}`);
    await screen.findAllByText("Mia Kohl is home.");
    expect(screen.getByTestId("answer-line").textContent).toBe("Online, 1 item hidden");
    await user.click(screen.getByRole("button", { name: "See what was sent" }));
    const d = await screen.findByTestId("sent-text");
    expect((await within(d).findByTestId("sent-text-body")).textContent).toBe(w.cleaned.recorder[0]);
    expect(d.textContent).toContain("[PERSON_1] stands for Mia Kohl");
    expect(d.textContent).toContain("Claude got this text");
  });
});
