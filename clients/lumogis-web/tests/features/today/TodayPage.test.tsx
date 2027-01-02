// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Today page (LUM-950): parts that load on their own, what is left out, what is said
// when something could not be read, and what is new this week.

import { focusManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ApiClient } from "../../../src/api/client";
import type { NewEntries, NewEntry, TodayAppointments, TodayHouse, TodayResponse } from "../../../src/api/today";
import { AccessTokenStore } from "../../../src/api/tokens";
import { buildShellNav, pathToNavKey } from "../../../src/components/shell/navItems";
import { formatMentionDate } from "../../../src/features/entities/EntityMentions";
import { TodayPage } from "../../../src/features/today/TodayPage";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { reminder } from "../reminders/fakeReminders";

interface Net {
  day: TodayResponse;
  appointments: TodayAppointments;
  house: TodayHouse | 503;
  fresh: NewEntries | 503;
  calls: string[];
}

const NOTHING_NEW: NewEntries = {
  total: 0,
  counts: { person: 0, org: 0, project: 0, concept: 0, other: 0 },
  entries: [],
  appears_with: [],
};

const FOUND = "2026-12-28T12:00:00Z";

const entry = (id: string, name: string, over: Partial<NewEntry> = {}): NewEntry => ({
  id,
  name,
  kind: "person",
  items: 1,
  source_kind: "document",
  source_title: "Lease.pdf",
  found_at: FOUND,
  ...over,
});

const fresh = (entries: NewEntry[], counts: Partial<NewEntries["counts"]>, total = entries.length): NewEntries => ({
  total,
  counts: { ...NOTHING_NEW.counts, ...counts },
  entries,
  appears_with: [],
});

const EMPTY = (): Net => ({
  day: { date: "2026-12-28", reminders: [], email: { count: 0, items: [] } },
  appointments: { connected: true, incomplete: false, items: [] },
  house: { connected: true, incomplete: false, items: [] },
  fresh: NOTHING_NEW,
  calls: [],
});

function show(net: Net) {
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const path = new URL(String(input), "http://x").pathname;
    const user = { id: "u1", email: "a@b.c", role: "user" };
    if (path.includes("/auth/refresh")) {
      return jsonResponse(200, { access_token: "ax", token_type: "bearer", expires_in: 900, user });
    }
    if (path.includes("/auth/me")) return jsonResponse(200, user);
    net.calls.push(`${init?.method ?? "GET"} ${path}`);
    if (path.endsWith("/done")) return new Response(null, { status: 204 });
    if (path === "/api/v1/me/today") return jsonResponse(200, net.day);
    if (path === "/api/v1/me/today/appointments") return jsonResponse(200, net.appointments);
    if (path === "/api/v1/kg/new") {
      if (net.fresh === 503) return jsonResponse(503, { detail: { code: "store_unavailable" } });
      return jsonResponse(200, net.fresh);
    }
    if (net.house === 503) return jsonResponse(503, { detail: { code: "house_unavailable" } });
    return jsonResponse(200, net.house);
  });
  const client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as typeof fetch });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (page: boolean) => (
    <QueryClientProvider client={queryClient}>
      <AuthProvider client={client}>
        <MemoryRouter>{page ? <TodayPage /> : null}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>
  );
  const view = render(tree(true));
  /** Leave the page and come back, with the same cache. */
  return () => {
    view.rerender(tree(false));
    view.rerender(tree(true));
  };
}

const section = async (name: string) => within(await screen.findByRole("region", { name }));
const noSection = (name: string) => expect(screen.queryByRole("region", { name })).toBeNull();
/** Every part has arrived: no loading line is left. */
const loaded = (net: Net) =>
  waitFor(() => {
    expect(net.calls).toHaveLength(4);
    expect(screen.queryByText(/^Loading/)).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });

beforeEach(() => seedSignedInDevice("u1"));
afterEach(() => vi.restoreAllMocks());

describe("TodayPage", () => {
  it("shows the four parts", async () => {
    const net = EMPTY();
    net.appointments.items = [{ time: "10:40", title: "Dentist <b>x</b>", location: "High St", all_day: false }];
    net.day.reminders = [reminder({ state: "due", text: "Pay the rent" })];
    net.day.email = { count: 3, items: [{ id: "s", title: "Invoice", sender: "Landlord", when: "Monday" }] };
    net.house = {
      connected: true,
      incomplete: false,
      items: [
        { kind: "open", name: "Kitchen window", words: "open", room: "Kitchen", since: "05:05" },
        { kind: "bins", name: "Recycling", words: "today", room: null, since: null },
        { kind: "battery", name: "Hall sensor", words: "8%", room: null, since: null },
      ],
    };
    show(net);
    await loaded(net);

    const events = await section("Appointments");
    // Plain text: markup in an invitation is shown, not run.
    expect(events.getByText("Dentist <b>x</b>")).toBeInTheDocument();
    expect(events.getByText("10:40 · High St")).toBeInTheDocument();
    expect((await section("Reminders")).getByRole("button", { name: "Done" })).toBeInTheDocument();
    const mail = await section("Email");
    expect(mail.getByRole("link", { name: "Open email" })).toHaveAttribute("href", "/email");
    expect(mail.getByText("Landlord · Monday")).toBeInTheDocument();
    const house = await section("House");
    expect(house.getByText("Kitchen window: open")).toBeInTheDocument();
    expect(house.getByText("Kitchen · since 05:05")).toBeInTheDocument();
    expect(house.getByText("Bins today: Recycling")).toBeInTheDocument();
    expect(house.getByText("Hall sensor: battery 8%")).toBeInTheDocument();
    expect(screen.queryByText("Nothing for today")).toBeNull();
  });

  it("reads the reminders again after Done", async () => {
    const net = EMPTY();
    net.day.reminders = [reminder({ id: "d", state: "due" })];
    show(net);
    await userEvent.click(await screen.findByRole("button", { name: "Done" }));
    await waitFor(() => expect(net.calls.filter((c) => c === "GET /api/v1/me/today")).toHaveLength(2));
  });

  it("keeps an answer for a minute, also when the window gets focus again", async () => {
    const net = EMPTY();
    const comeBack = show(net);
    await loaded(net);
    focusManager.setFocused(false);
    focusManager.setFocused(true);
    comeBack();
    await new Promise((done) => setTimeout(done, 50));
    focusManager.setFocused(undefined);
    expect(net.calls).toHaveLength(4);
  });

  it("says there is nothing, and shows no empty part", async () => {
    const net = EMPTY();
    net.house = { connected: false, incomplete: false, items: [] };
    show(net);
    expect(await screen.findByText("Nothing for today")).toBeInTheDocument();
    ["Appointments", "Reminders", "Email", "House", "New this week"].forEach(noSection);
    expect(screen.queryByText(/No calendar yet/)).toBeNull();
  });

  it("points to Settings without a calendar", async () => {
    const net = EMPTY();
    net.appointments.connected = false;
    show(net);
    const link = await screen.findByRole("link", { name: "Add one in Settings, Calendar" });
    expect(link).toHaveAttribute("href", "/settings/calendar");
  });

  it("says what could not be read", async () => {
    const net = EMPTY();
    net.appointments.incomplete = true;
    net.day.email = null;
    net.house = { connected: true, incomplete: true, items: [] };
    show(net);
    expect(await screen.findByText("One of your calendars couldn't be read.")).toBeInTheDocument();
    expect(await screen.findByText("Lumogis couldn't read your email just now.")).toBeInTheDocument();
    expect(await screen.findByText("Something may be missing.")).toBeInTheDocument();
    expect(screen.queryByText("Nothing for today")).toBeNull();
  });

  it("shows the rest when the house cannot be read, and tries again", async () => {
    const net = EMPTY();
    net.house = 503;
    net.day.reminders = [reminder()];
    show(net);
    expect(await screen.findByText("The house couldn't be read just now.")).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Reminders" })).toBeInTheDocument();
    await loaded(net);
    net.house = EMPTY().house;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByText("The house couldn't be read just now.")).toBeNull());
  });

  it("shows one new entry after Nothing for today, without dating an event", async () => {
    const net = EMPTY();
    net.fresh = fresh([entry("a b", "Lena <i>x</i>")], { person: 1 });
    show(net);
    await loaded(net);
    const part = await section("New this week");
    expect(screen.getByText("Nothing for today")).toBeInTheDocument();
    expect(part.getByText("1 new in the last 7 days: 1 person.")).toBeInTheDocument();
    // Every word of the card: the date is when Lumogis found it, and markup stays text.
    expect(screen.getByTestId("new-highlight").textContent).toBe(
      `Lena <i>x</i>First found in the document “Lease.pdf”, ${formatMentionDate(FOUND)}`,
    );
    expect(part.getByRole("link", { name: "Lena <i>x</i>" })).toHaveAttribute("href", "/map?entry=a+b");
    expect(part.queryByRole("list")).toBeNull();
    expect(part.queryByRole("button")).toBeNull();
  });

  it("says where the highlight was found and what it appears with", async () => {
    const net = EMPTY();
    net.fresh = fresh([entry("l", "Lena", { items: 3, source_kind: "chat", source_title: null })], { person: 1 });
    net.fresh.appears_with = [
      { id: "a", name: "Acme" },
      { id: "b", name: "Berlin move" },
      { id: "c", name: "Sam" },
    ];
    show(net);
    await loaded(net);
    const part = await section("New this week");
    expect(screen.getByTestId("new-highlight").textContent).toBe(
      `LenaFirst found in a chat, ${formatMentionDate(FOUND)}In 3 documents, chats or notesAppears with Acme, Berlin move and Sam`,
    );
    expect(part.getByRole("link", { name: "Berlin move" })).toHaveAttribute("href", "/map?entry=b");
  });

  it("lists five, shows the rest on request, then points to the map", async () => {
    const net = EMPTY();
    const others = Array.from({ length: 19 }, (_, i) => entry(`i${i}`, `Idea ${i}`, { kind: "concept" }));
    others[0] = { ...others[0]!, source_kind: "note", source_title: null };
    net.fresh = fresh([entry("l", "Lena"), ...others], { person: 1, org: 3, concept: 19, other: 2 }, 25);
    show(net);
    await loaded(net);
    const part = await section("New this week");
    expect(part.getByText("25 new in the last 7 days: 1 person, 3 organisations, 19 ideas, 2 others.")).toBeInTheDocument();
    expect(part.getAllByRole("listitem")).toHaveLength(5);
    expect(part.getByRole("link", { name: /^Idea 0/ })).toHaveTextContent(`In a note · ${formatMentionDate(FOUND)}`);
    expect(part.getByRole("link", { name: /^Idea 1/ })).toHaveTextContent(`In the document “Lease.pdf” · ${formatMentionDate(FOUND)}`);
    expect(part.getByRole("link", { name: /^Idea 1/ })).toHaveAttribute("href", "/map?entry=i1");
    expect(part.queryByRole("link", { name: /more on the map/ })).toBeNull();

    await userEvent.click(part.getByRole("button", { name: "Show more" }));
    expect(part.getAllByRole("listitem")).toHaveLength(19);
    expect(part.queryByRole("button", { name: "Show more" })).toBeNull();
    expect(part.getByRole("link", { name: "and 5 more on the map" })).toHaveAttribute("href", "/map");
  });

  it("shows the rest when what is new cannot be read, and tries again", async () => {
    const net = EMPTY();
    net.fresh = 503;
    net.day.reminders = [reminder()];
    show(net);
    expect(await screen.findByText("Lumogis couldn't load what is new.")).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Reminders" })).toBeInTheDocument();
    await loaded(net);
    net.fresh = fresh([entry("l", "Lena")], { person: 1 });
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: "Lena" })).toBeInTheDocument();
  });

  it("is in the menu after Reminders, under More on a phone", () => {
    const nav = buildShellNav({ emailActive: false, canAct: false, isAdmin: false });
    expect(nav.primary.map((i) => i.href).slice(-3)).toEqual(["/reminders", "/today", "/map"]);
    expect(nav.more.map((i) => i.href)).toContain("/today");
    expect(nav.tabs.map((i) => i.href)).not.toContain("/today");
    expect(pathToNavKey("/today")).toBe("today");
  });
});
