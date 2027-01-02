// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1222 — "What Lumogis knows about you". The fake answers as the routes in the plan do.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { ApiClient } from "../../../src/api/client";
import type { Fact, FactOffer } from "../../../src/api/facts";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { MeFactsView } from "../../../src/features/me/MeFactsView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

vi.mock("../../../src/copy/feedback", () => ({ notifySaved: vi.fn(), notifyDone: vi.fn(), notifyError: vi.fn() }));

function fact(over: Partial<Fact> = {}): Fact {
  return {
    id: "f1",
    text: "My shoe size is 42 wide.",
    mine: true,
    shared: false,
    shared_by: null,
    source: { kind: "told", conversation_id: "c1", title: "Shoes" },
    said_at: "2026-12-28T10:00:00Z",
    updated_at: "2026-12-28T10:00:00Z",
    ...over,
  };
}

const OFFER: FactOffer = {
  id: "o1",
  text: "I am allergic to nuts.",
  conversation_id: "c2",
  title: "Dinner",
  said_at: "2026-12-28T10:00:00Z",
};

interface State {
  facts: Fact[];
  offers: FactOffer[];
  useFacts: boolean;
  canNotice: boolean;
  addStatus?: number;
}

function mount(over: Partial<State> = {}) {
  const state: State = { facts: [fact()], offers: [], useFacts: true, canNotice: true, ...over };
  const calls: Array<{ method: string; path: string; body: unknown }> = [];
  const instructions = () => ({
    about_you: "I am a nurse",
    answer_style: "",
    enabled: true,
    use_facts: state.useFacts,
    notice_facts: true,
    active: true,
    limits: { about_you: 1000, answer_style: 1000 },
    updated_at: null,
  });
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const path = new URL(String(input), "http://x").pathname;
    const method = init?.method ?? "GET";
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined;
    if (path === "/api/v1/auth/me") return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
    if (method !== "GET") calls.push({ method, path, body });
    if (path === "/api/v1/me/instructions") {
      if (method === "PUT" && typeof body?.use_facts === "boolean") state.useFacts = body.use_facts;
      return jsonResponse(200, instructions());
    }
    if (path === "/api/v1/me/facts" && method === "GET") {
      return jsonResponse(200, {
        facts: state.facts,
        offers: state.offers,
        can_notice: state.canNotice,
        limits: { text: 300, facts: 300 },
      });
    }
    if (path === "/api/v1/me/facts" && method === "POST") {
      if (state.addStatus) return jsonResponse(state.addStatus, { detail: "too_many_facts" });
      const made = fact({ id: String(body!.id), text: String(body!.text), source: { kind: "typed", conversation_id: null, title: null } });
      state.facts = [...state.facts, made];
      return jsonResponse(201, made);
    }
    const [, id, verb] = /^\/api\/v1\/me\/facts\/([^/]+)(?:\/(keep|dismiss))?$/.exec(path) ?? [];
    if (verb === "keep") {
      state.offers = state.offers.filter((o) => o.id !== id);
      return jsonResponse(200, fact({ id }));
    }
    if (verb === "dismiss") {
      state.offers = state.offers.filter((o) => o.id !== id);
      return new Response(null, { status: 204 });
    }
    if (method === "PATCH") {
      state.facts = state.facts.map((f) => (f.id === id ? { ...f, ...body } as Fact : f));
      return jsonResponse(200, state.facts.find((f) => f.id === id));
    }
    if (method === "DELETE") {
      state.facts = state.facts.filter((f) => f.id !== id);
      return new Response(null, { status: 204 });
    }
    return jsonResponse(404, {});
  });
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <AuthProvider client={client} tokens={store} skipRefreshOnMount>
          <MeFactsView />
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { calls };
}

describe("MeFactsView", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    seedSignedInDevice("u1");
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("shows each fact with its source, About you, and no actions on another member's fact", async () => {
    mount({
      facts: [
        fact(),
        fact({ id: "f2", text: "I like tea.", source: { kind: "noticed", conversation_id: null, title: null } }),
        fact({ id: "f3", text: "I drive on Fridays.", mine: false, shared: true, shared_by: "Anna", source: { kind: "typed", conversation_id: null, title: null } }),
      ],
    });
    const rows = await screen.findAllByTestId("fact-row");
    expect(rows[0]).toHaveTextContent("You told Lumogis in Shoes");
    expect(within(rows[0]!).getByRole("link", { name: "Shoes" })).toHaveAttribute("href", "/chat/c1");
    expect(rows[1]).toHaveTextContent("Lumogis noticed this in a chat you deleted");
    expect(rows[2]).toHaveTextContent("Shared by Anna");
    expect(within(rows[2]!).queryByRole("button")).toBeNull();
    expect(screen.getByLabelText("About you")).toHaveValue("I am a nurse");
  });

  it("corrects a fact and puts the keyboard back on Correct", async () => {
    const { calls } = mount();
    await userEvent.click(await screen.findByRole("button", { name: "Correct: My shoe size is 42 wide." }));
    const box = screen.getByLabelText("Correct this fact");
    expect(box).toHaveFocus();
    await userEvent.clear(box);
    await userEvent.type(box, "My shoe size is 43.{Enter}");
    const again = await screen.findByRole("button", { name: "Correct: My shoe size is 43." });
    expect(calls).toContainEqual({ method: "PATCH", path: "/api/v1/me/facts/f1", body: { text: "My shoe size is 43." } });
    await waitFor(() => expect(again).toHaveFocus());
  });

  it("deletes only after the dialog, says the chat stays, and moves focus to the next fact", async () => {
    const { calls } = mount({ facts: [fact(), fact({ id: "f2", text: "I like tea." })] });
    await userEvent.click(await screen.findByRole("button", { name: "Delete: My shoe size is 42 wide." }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("The chat where you said it stays, and so does a chat summary you shared.");
    expect(calls).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete fact" }));
    await waitFor(() => expect(screen.queryByText("My shoe size is 42 wide.")).toBeNull());
    expect(calls).toContainEqual({ method: "DELETE", path: "/api/v1/me/facts/f1", body: undefined });
    await waitFor(() => expect(screen.getByRole("button", { name: "Correct: I like tea." })).toHaveFocus());
  });

  it("moves focus to the add box when the last fact is deleted", async () => {
    mount();
    await userEvent.click(await screen.findByRole("button", { name: /^Delete:/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Delete fact" }));
    await waitFor(() => expect(screen.getByLabelText("One thing to remember")).toHaveFocus());
  });

  it("shares only after saying who sees it; stopping needs no question", async () => {
    const { calls } = mount();
    await userEvent.click(await screen.findByRole("button", { name: /^Share:/ }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent(
      "Everyone in the household can see it, and their chats can use it, also with an online model if they use one.",
    );
    expect(calls).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Share" }));
    await userEvent.click(await screen.findByRole("button", { name: /^Stop sharing:/ }));
    await waitFor(() => expect(calls.map((c) => c.body)).toEqual([{ shared: true }, { shared: false }]));
  });

  it("adds a fact with a page-made id", async () => {
    const { calls } = mount({ facts: [] });
    await userEvent.type(await screen.findByLabelText("One thing to remember"), "  I like tea.  {Enter}");
    expect(await screen.findByRole("button", { name: "Correct: I like tea." })).toBeTruthy();
    expect(calls[0]!.body).toEqual({ id: expect.stringMatching(/^[0-9a-f-]{36}$/), text: "I like tea." });
  });

  it("says nothing was saved at the limit", async () => {
    mount({ addStatus: 409 });
    await userEvent.type(await screen.findByLabelText("One thing to remember"), "One more.{Enter}");
    expect(await screen.findByText("You have 300 facts, which is the most Lumogis keeps. Delete one first.")).toBeTruthy();
  });

  it("keeps an offer with the changed text and says it isn't used while the switch is off", async () => {
    const { calls } = mount({ offers: [OFFER], useFacts: false });
    expect(await screen.findByTestId("facts-off")).toHaveTextContent('"Use this in my chats" is switched off');
    const box = screen.getByLabelText("Fact Lumogis noticed");
    await userEvent.clear(box);
    await userEvent.type(box, "I am allergic to peanuts.");
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    await waitFor(() =>
      expect(calls).toContainEqual({ method: "POST", path: "/api/v1/me/facts/o1/keep", body: { text: "I am allergic to peanuts." } }),
    );
    expect(screen.queryByTestId("fact-offer")).toBeNull();
  });

  it("refuses an offer", async () => {
    const { calls } = mount({ offers: [OFFER] });
    await userEvent.click(await screen.findByRole("button", { name: "No" }));
    await waitFor(() => expect(screen.queryByTestId("fact-offer")).toBeNull());
    expect(calls.map((c) => c.path)).toEqual(["/api/v1/me/facts/o1/dismiss"]);
    expect(screen.getByText("Not saved.")).toBeTruthy();
    expect(screen.getByTestId("fact-offers")).toHaveFocus();
  });

  it("saves About you and each switch on its own field only", async () => {
    const { calls } = mount({ canNotice: false });
    await userEvent.type(await screen.findByLabelText("About you"), "!");
    const about = screen.getByLabelText("About you").closest("[data-slot='card']") as HTMLElement;
    await userEvent.click(within(about).getByRole("button", { name: "Save" }));
    await userEvent.click(screen.getByRole("switch", { name: "Use this in my chats" }));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Use this in my chats" })).not.toBeChecked());
    await userEvent.click(screen.getByRole("switch", { name: "Offer me things noticed in my chats" }));
    await waitFor(() =>
      expect(calls.map((c) => c.body)).toEqual([{ about_you: "I am a nurse!" }, { use_facts: false }, { notice_facts: false }]),
    );
    expect(screen.getByText(/can't notice things with the AI model/)).toBeTruthy();
  });
});
