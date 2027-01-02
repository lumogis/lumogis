// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the Lists page (LUM-1198) against a fake Core: add, duplicate, tick, untick,
// failures, read-only and unreadable lists, the empty and not-connected states, a change that
// may have gone through, and the five-second refresh standing still during a write.

import { focusManager, onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import type { HouseList } from "../../../src/api/lists";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { buildShellNav, pathToNavKey } from "../../../src/components/shell/navItems";
import { ListsPage } from "../../../src/features/lists/ListsPage";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function shopping(over: Partial<HouseList> = {}): HouseList {
  return {
    id: "todo.shopping_list",
    name: "Shopping list",
    can_add: true,
    can_tick: true,
    readable: true,
    more: 0,
    items: [
      { uid: "1", text: "bread", done: false },
      { uid: "2", text: "butter", done: true },
    ],
    ...over,
  };
}

interface Net {
  lists: HouseList[];
  reads: number;
  writes: Array<{ method: string; path: string; body: Record<string, unknown> }>;
  /** What GET answers instead of the lists. */
  readFails: { status: number; code: string } | null;
  /** What the next write answers instead of doing it. */
  writeFails: { status: number; code: string } | null;
  /** While set, a write waits for it. */
  hold: Promise<void> | null;
  /** While set, a read waits for it. */
  holdReads: Promise<void> | null;
  /** No signal: every list request fails as `fetch` does. */
  offline: boolean;
  role: "user" | "admin";
}

function makeNet(over: Partial<Net> = {}): Net {
  return { lists: [shopping()], reads: 0, writes: [], readFails: null, writeFails: null, hold: null, holdReads: null, offline: false, role: "user", ...over };
}

function buildClient(net: Net): ApiClient {
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const path = new URL(String(input), "http://x").pathname;
    const method = init?.method ?? "GET";
    const user = { id: "u1", email: "a@b.c", role: net.role };
    if (path.includes("/auth/refresh")) return json(200, { access_token: "ax", token_type: "bearer", expires_in: 900, user });
    if (path.includes("/auth/me")) return json(200, user);
    if (net.offline && path.startsWith("/api/v1/lists")) throw new TypeError("Failed to fetch");
    if (path === "/api/v1/lists") {
      net.reads += 1;
      if (net.holdReads) await net.holdReads;
      if (net.readFails) return json(net.readFails.status, { detail: { code: net.readFails.code } });
      return json(200, { lists: net.lists });
    }
    const match = path.match(/^\/api\/v1\/lists\/([^/]+)\/items$/);
    if (match) {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      net.writes.push({ method, path, body });
      if (net.hold) await net.hold;
      if (net.writeFails) return json(net.writeFails.status, { detail: { code: net.writeFails.code } });
      const list = net.lists.find((l) => l.id === decodeURIComponent(match[1]!))!;
      if (method === "POST") {
        const text = String(body.text);
        if (list.items.some((i) => !i.done && i.text === text)) return json(200, { result: "already_there" });
        net.lists = net.lists.map((l) =>
          l.id === list.id ? { ...l, items: [...l.items, { uid: `n${net.writes.length}`, text, done: false }] } : l,
        );
        return json(200, { result: "added" });
      }
      net.lists = net.lists.map((l) =>
        l.id === list.id ? { ...l, items: l.items.map((i) => (i.uid === body.uid ? { ...i, done: body.done === true } : i)) } : l,
      );
      return json(200, { result: "ok" });
    }
    return json(404, { detail: { error: "unexpected" } });
  });
  return new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
}

function renderPage(net: Net) {
  const queries = new QueryClient();
  return render(
    <MemoryRouter initialEntries={["/lists"]}>
      <QueryClientProvider client={queries}>
        <AuthProvider client={buildClient(net)} tokens={new AccessTokenStore()}>
          <ListsPage />
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

const addBox = () => screen.findByRole("textbox", { name: "Add to Shopping list" });
const box = (text: string) => screen.getByRole("checkbox", { name: text });

beforeEach(() => seedSignedInDevice("u1"));
afterEach(() => {
  onlineManager.setOnline(true);
  focusManager.setFocused(undefined);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("the menu", () => {
  it("shows Lists only with Home Assistant, before Email, under More on a phone", () => {
    const without = buildShellNav({ emailActive: true, canAct: false, isAdmin: false });
    expect(without.primary.map((i) => i.label)).not.toContain("Lists");
    const withIt = buildShellNav({ listsAvailable: true, emailActive: true, canAct: false, isAdmin: false });
    expect(withIt.primary.map((i) => i.label)).toEqual(["Chat", "Search", "Library", "Notes", "Reminders", "Today", "Map", "Lists", "Email"]);
    expect(withIt.more.map((i) => i.label)).toEqual(["Reminders", "Today", "Map", "Lists", "Email", "Settings"]);
    expect(pathToNavKey("/lists")).toBe("lists");
  });
});

describe("ListsPage", () => {
  it("adds with Enter, keeps the focus and empties the box only after it worked", async () => {
    const net = makeNet();
    const user = userEvent.setup();
    renderPage(net);
    const input = await addBox();
    await user.type(input, "milk{Enter}");
    expect(await screen.findByRole("checkbox", { name: "milk" })).not.toBeChecked();
    await waitFor(() => expect(input).toHaveValue(""));
    expect(input).toHaveFocus();
    expect(net.writes).toEqual([{ method: "POST", path: "/api/v1/lists/todo.shopping_list/items", body: { text: "milk" } }]);
  });

  it("says when the item is already there", async () => {
    const user = userEvent.setup();
    renderPage(makeNet());
    await user.type(await addBox(), "bread{Enter}");
    expect(await screen.findByRole("status", { name: "" })).toHaveTextContent("“bread” is already on the list.");
  });

  it("ticks and unticks; ticked items wait in a closed part", async () => {
    const net = makeNet();
    const user = userEvent.setup();
    renderPage(net);
    await screen.findByRole("checkbox", { name: "bread" });
    expect(screen.queryByRole("checkbox", { name: "butter" })).toBeNull();
    await user.click(box("bread"));
    await user.click(await screen.findByRole("button", { name: "Ticked (2)" }));
    expect(box("bread")).toBeChecked();
    await user.click(box("butter"));
    await waitFor(() => expect(net.writes.map((w) => w.body)).toEqual([{ uid: "1", done: true }, { uid: "2", done: false }]));
    await screen.findByRole("button", { name: "Ticked (1)" });
    expect(box("butter")).not.toBeChecked();
  });

  it("puts a tick back and says why when Home Assistant does not take it", async () => {
    const net = makeNet({ writeFails: { status: 503, code: "home_assistant_unreachable" } });
    const user = userEvent.setup();
    renderPage(net);
    await user.click(await screen.findByRole("checkbox", { name: "bread" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Lumogis couldn't reach Home Assistant.");
    expect(box("bread")).not.toBeChecked();
  });

  it("keeps the text when it may or may not be on the list", async () => {
    const net = makeNet({ writeFails: { status: 504, code: "list_write_unknown" } });
    const user = userEvent.setup();
    renderPage(net);
    const input = await addBox();
    const before = net.reads;
    await user.type(input, "milk{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("“milk” may be on the list: check before you add it again.");
    expect(input).toHaveValue("milk");
    await waitFor(() => expect(net.reads).toBeGreaterThan(before));
  });

  it("a read-only list has no Add box and says why; an unreadable one leaves the others", async () => {
    renderPage(
      makeNet({
        lists: [
          shopping({ id: "todo.a", name: "Fixed", can_add: false, can_tick: false }),
          shopping({ id: "todo.b", name: "Broken", readable: false, items: [] }),
          shopping(),
        ],
      }),
    );
    expect(await screen.findByText("This list can be read here but not changed.")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Add to Fixed" })).toBeNull();
    expect(screen.getAllByRole("checkbox", { name: "bread" })[0]).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("Lumogis couldn't read this list.")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Add to Shopping list" })).toBeInTheDocument();
  });

  it("says how to make a list when there is none", async () => {
    renderPage(makeNet({ lists: [] }));
    expect(await screen.findByText("No lists yet")).toBeInTheDocument();
  });

  it.each([
    ["user", null],
    ["admin", "/settings/home-assistant"],
  ] as const)("without Home Assistant a %s is told where lists come from", async (role, href) => {
    renderPage(makeNet({ role, readFails: { status: 409, code: "house_not_connected" } }));
    expect(await screen.findByText("Shared lists come from Home Assistant.")).toBeInTheDocument();
    const link = screen.queryByRole("link", { name: "Connect Home Assistant" });
    expect(link?.getAttribute("href") ?? null).toBe(href);
  });

  it("offers Retry when nothing could be loaded", async () => {
    const net = makeNet({ readFails: { status: 503, code: "home_assistant_unreachable" } });
    const user = userEvent.setup();
    renderPage(net);
    await screen.findByText("Your lists couldn't be loaded.");
    net.readFails = null;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("checkbox", { name: "bread" })).toBeInTheDocument();
  });

  it("reads again every five seconds, stands still during a write, and keeps the lists when a refresh fails", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let release = () => {};
    const net = makeNet();
    renderPage(net);
    const input = await addBox();
    const first = net.reads;
    await act(() => vi.advanceTimersByTimeAsync(5_100));
    await waitFor(() => expect(net.reads).toBe(first + 1));

    net.hold = new Promise<void>((resolve) => (release = resolve));
    fireEvent.change(input, { target: { value: "milk" } });
    fireEvent.submit(input.closest("form")!);
    await waitFor(() => expect(net.writes).toHaveLength(1));
    const during = net.reads;
    await act(() => vi.advanceTimersByTimeAsync(16_000));
    expect(net.reads).toBe(during);
    await act(async () => release());
    await screen.findByRole("checkbox", { name: "milk" });

    net.readFails = { status: 503, code: "home_assistant_unreachable" };
    await act(() => vi.advanceTimersByTimeAsync(5_100));
    expect(await screen.findByText(/may be out of date/)).toBeInTheDocument();
    expect(within(document.body).getByRole("checkbox", { name: "bread" })).toBeInTheDocument();
  });

  it("without signal a tick goes back at once and says why", async () => {
    const net = makeNet();
    const user = userEvent.setup();
    renderPage(net);
    const bread = await screen.findByRole("checkbox", { name: "bread" });
    net.offline = true;
    onlineManager.setOnline(false);
    await user.click(bread);
    expect(await screen.findByRole("alert")).toHaveTextContent("Lumogis can't be reached.");
    expect(box("bread")).not.toBeChecked();
  });

  it("without signal an add says why and keeps the text", async () => {
    const net = makeNet();
    const user = userEvent.setup();
    renderPage(net);
    const input = await addBox();
    net.offline = true;
    onlineManager.setOnline(false);
    await user.type(input, "milk{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("Lumogis can't be reached.");
    expect(input).toHaveValue("milk");
    expect(input).not.toHaveAttribute("readonly");
  });

  it("opened without signal it says so instead of loading for ever", async () => {
    onlineManager.setOnline(false);
    renderPage(makeNet({ offline: true }));
    expect(await screen.findByText("Your lists couldn't be loaded.")).toBeInTheDocument();
    expect(screen.getByText(/Lumogis can't be reached\./)).toBeInTheDocument();
  });

  it("takes the next item while the lists are still being read again", async () => {
    let release = () => {};
    const net = makeNet();
    const user = userEvent.setup();
    renderPage(net);
    const input = await addBox();
    const before = net.reads;
    net.holdReads = new Promise<void>((resolve) => (release = resolve));
    await user.type(input, "milk{Enter}");
    await waitFor(() => expect(net.reads).toBe(before + 1));
    await waitFor(() => expect(input).not.toHaveAttribute("readonly"));
    await user.type(input, "eggs");
    expect(input).toHaveValue("eggs");
    await act(async () => release());
    expect(await screen.findByRole("checkbox", { name: "milk" })).toBeInTheDocument();
  });

  it("coming back to the tab does not read over a change on the way", async () => {
    let release = () => {};
    const net = makeNet();
    const user = userEvent.setup();
    renderPage(net);
    const bread = await screen.findByRole("checkbox", { name: "bread" });
    net.hold = new Promise<void>((resolve) => (release = resolve));
    await user.click(bread);
    await waitFor(() => expect(net.writes).toHaveLength(1));
    const during = net.reads;
    await act(async () => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    expect(net.reads).toBe(during);
    await user.click(screen.getByRole("button", { name: "Ticked (2)" }));
    expect(box("bread")).toBeChecked();
    await act(async () => release());
    await waitFor(() => expect(net.reads).toBeGreaterThan(during));
  });
});
