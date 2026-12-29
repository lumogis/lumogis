// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Settings → Calendar: the member's calendars, what is said when one fails, and removing.
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { CalendarView } from "../../../src/features/me/CalendarView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

beforeEach(() => {
  seedSignedInDevice("admin");
});

function row(over: Record<string, unknown> = {}) {
  return {
    id: "cal-1",
    name: "Family",
    source_type: "caldav",
    url: "https://calendar.google.com/#0123456789abcdef",
    category: "calendar",
    active: true,
    poll_interval: 3600,
    last_polled_at: "2026-08-18T09:00:00Z",
    last_signal_at: null,
    polling_active: true,
    ...over,
  };
}

function renderView(sources: unknown[], answer: "ok" | "taken" = "ok") {
  const user = { id: "admin", email: "admin@home.lan", role: "admin" as const };
  const calls: { url: string; method?: string; body?: unknown }[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, method: init?.method });
    if (url.includes("/api/v1/auth/me")) return jsonResponse(200, user);
    if (url.endsWith("/api/v1/me/calendars/check"))
      return jsonResponse(200, { ok: true, error: null, names: ["Theirs"], events: [], unreadable: 0 });
    if (url.endsWith("/api/v1/me/calendars")) {
      calls[calls.length - 1].body = JSON.parse(String(init?.body));
      return answer === "taken"
        ? jsonResponse(409, { detail: { code: "already_added" } })
        : jsonResponse(200, { source_id: "cal-1", name: "Family", replaced: true });
    }
    if (init?.method === "DELETE") return jsonResponse(200, { status: "deleted", source_id: "cal-1" });
    if (url.endsWith("/sources")) return jsonResponse(200, { sources, total: sources.length });
    return jsonResponse(404, { detail: "not found" });
  });
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
  render(
    <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
      <MemoryRouter>
        <CalendarView />
      </MemoryRouter>
    </AuthProvider>,
  );
  return calls;
}

describe("CalendarView", () => {
  it("lists calendars only, above the add form", async () => {
    renderView([row(), row({ id: "f", name: "Household feed", source_type: "rss" })]);
    expect(await screen.findByText("Family")).toBeInTheDocument();
    expect(screen.queryByText("Household feed")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Your calendars" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Add a calendar" })).toBeInTheDocument();
  });

  it("says there is no calendar yet, without a word about mailboxes", async () => {
    renderView([]);
    expect(await screen.findByText("No calendar yet")).toBeInTheDocument();
    expect(screen.getByText("Lumogis can read your calendar, so it knows what your day looks like.")).toBeInTheDocument();
    expect(screen.queryByText(/Mailboxes/)).not.toBeInTheDocument();
  });

  it.each([
    ["credential", "Use Change link or login and type the current password; nothing is lost."],
    ["link_gone", "Use Change link or login and paste the new link; nothing is lost."],
    ["not_a_calendar", "There is no calendar at this address any more."],
    ["address_refused", "Lumogis can't use this address."],
    ["too_large", "This calendar is too large to read by link."],
    ["network", "Lumogis couldn't reach it."],
    ["events_unreadable", "Some events in this calendar couldn't be read."],
    [
      "leads_home",
      "This site now points to an address in your home network, so Lumogis no longer reads it. If the address is yours, use Change link or login and paste the link again; nothing is lost.",
    ],
  ])("says what %s means", async (code, sentence) => {
    renderView([row({ last_poll_error_code: code })]);
    expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
  });

  it("removes a calendar after saying what goes with it", async () => {
    const calls = renderView([row()]);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Actions for Family" }));
    await user.click(await screen.findByRole("menuitem", { name: "Remove" }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent(
      "Lumogis stops reading it and forgets its appointments, past ones and shared copies too. Coming ones that another of your calendars has stay. Your calendar itself doesn't change.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Remove Family" }));
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/sources/cal-1"))).toBe(true));
    expect(await screen.findByText("Calendar removed.")).toBeInTheDocument();
  });

  it.each(["credential", "link_gone", "not_a_calendar", "leads_home"])("offers to change a calendar that says %s", async (code) => {
    renderView([row({ last_poll_error_code: code })]);
    expect(await screen.findByRole("button", { name: "Change link or login" })).toBeInTheDocument();
  });

  it("keeps the change in the menu for a calendar that works", async () => {
    renderView([row()]);
    const user = userEvent.setup();
    await screen.findByText("Family");
    expect(screen.queryByRole("button", { name: "Change link or login" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Actions for Family" }));
    await user.click(await screen.findByRole("menuitem", { name: "Change link or login" }));
    expect(screen.getByRole("heading", { name: "Change link or login for Family" })).toBeInTheDocument();
  });

  async function changeTo(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: "Change link or login" }));
    await user.type(screen.getByLabelText("Private link"), "https://cal.example/new.ics");
    await user.click(screen.getByRole("button", { name: "Check" }));
    await screen.findByText("Found Theirs.");
    expect(screen.queryByLabelText("Name")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
  }

  it("changes the link of that calendar and keeps its name", async () => {
    const calls = renderView([row({ last_poll_error_code: "link_gone" })]);
    const user = userEvent.setup();
    await changeTo(user);
    expect(await screen.findByText("Calendar updated. Lumogis is reading it now.")).toBeInTheDocument();
    expect(calls.find((c) => c.body)?.body).toEqual({
      access: { kind: "link", link: "https://cal.example/new.ics" },
      name: "Family",
      replaces: "cal-1",
    });
    expect(screen.getByRole("heading", { name: "Add a calendar" })).toBeInTheDocument();
  });

  it("says when the new link is that of another calendar", async () => {
    renderView([row({ last_poll_error_code: "link_gone" })], "taken");
    await changeTo(userEvent.setup());
    expect(await screen.findByText("You already have this calendar in the list.")).toBeInTheDocument();
  });

  it("can give up changing", async () => {
    renderView([row({ last_poll_error_code: "credential" })]);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Change link or login" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("heading", { name: "Add a calendar" })).toBeInTheDocument();
  });
});
