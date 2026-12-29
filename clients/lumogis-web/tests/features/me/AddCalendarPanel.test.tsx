// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Adding a calendar: the fields of each choice, Check before Add, and the sentence of
// each refusal. Server text is never shown.
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { AddCalendarPanel } from "../../../src/features/me/AddCalendarPanel";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

beforeEach(() => {
  seedSignedInDevice("admin");
});

const OK = {
  ok: true,
  error: null,
  names: ["Family"],
  events: [{ title: "Dentist", when: "Monday 2 March 2026, 14:00" }],
  unreadable: 0,
  unencrypted: false,
};

function renderPanel(opts: { check?: () => Response; create?: () => Response } = {}) {
  const user = { id: "admin", email: "admin@home.lan", role: "admin" as const };
  const sent: { url: string; body: Record<string, unknown> }[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/api/v1/auth/me")) return jsonResponse(200, user);
    sent.push({ url, body: JSON.parse(String(init?.body)) as Record<string, unknown> });
    if (url.endsWith("/api/v1/me/calendars/check")) return opts.check?.() ?? jsonResponse(200, OK);
    if (url.endsWith("/api/v1/me/calendars")) {
      return opts.create?.() ?? jsonResponse(201, { source_id: "c", name: "Family", replaced: false });
    }
    return jsonResponse(404, { detail: "not found" });
  });
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
  const onAdded = vi.fn();
  render(
    <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
      <AddCalendarPanel onAdded={onAdded} />
    </AuthProvider>,
  );
  return { sent, onAdded, user: userEvent.setup() };
}

const checkButton = () => screen.getByRole("button", { name: "Check" });

describe("AddCalendarPanel", () => {
  it.each([true, false])("says when the address isn't encrypted (%s)", async (unencrypted) => {
    const { user } = renderPanel({ check: () => jsonResponse(200, { ...OK, unencrypted }) });
    await user.type(screen.getByLabelText("Private link"), "http://calendar.example/a.ics");
    await user.click(checkButton());
    expect(await screen.findByText("Found Family.")).toBeInTheDocument();
    expect(screen.queryByText(/isn't encrypted \(http\)/) !== null).toBe(unencrypted);
  });

  it.each([
    ["Google", ["Private link"], /Secret address in iCal format/],
    ["iCloud", ["Apple Account email", "App-specific password"], /Your normal password doesn't work here/],
    ["Proton", ["Private link"], /Share with anyone/],
    ["Outlook", ["Private link"], /copy the ICS link/],
    ["Another calendar, by link", ["Private link"], /ends in \.ics or begins with webcal/],
    ["Another calendar, by login (CalDAV)", ["Server address", "Username", "Password"], /Nextcloud/],
  ])("%s shows its fields and steps", async (choice, fields, step) => {
    const { user } = renderPanel();
    await user.click(screen.getByRole("radio", { name: choice }));
    for (const field of fields) expect(screen.getByLabelText(field)).toBeInTheDocument();
    expect(screen.queryByLabelText("Server address") !== null).toBe(fields.includes("Server address"));
    expect(screen.queryByLabelText("Private link") !== null).toBe(fields.includes("Private link"));
    expect(screen.getByRole("list")).toHaveTextContent(step);
    expect(screen.queryByText(/Treat this link like a password/) !== null).toBe(fields.includes("Private link"));
  });

  it("masks the link until Show", async () => {
    const { user } = renderPanel();
    expect(screen.getByLabelText("Private link")).toHaveAttribute("type", "password");
    await user.click(screen.getByRole("button", { name: "Show private link" }));
    expect(screen.getByLabelText("Private link")).toHaveAttribute("type", "text");
  });

  it("checks, shows the next appointments, then adds with the name it found", async () => {
    const { user, sent, onAdded } = renderPanel();
    expect(checkButton()).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Add calendar" })).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Private link"), " https://c.example/x.ics ");
    await user.click(checkButton());

    expect(await screen.findByText("Found Family.")).toBeInTheDocument();
    expect(screen.getByText("Dentist, Monday 2 March 2026, 14:00")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveValue("Family");
    await user.click(screen.getByRole("button", { name: "Add calendar" }));

    await waitFor(() => expect(onAdded).toHaveBeenCalledWith("Calendar added. Lumogis is reading it now."));
    expect(sent[1].body).toEqual({ access: { kind: "link", link: "https://c.example/x.ics" }, name: "Family" });
    expect(screen.getByLabelText("Private link")).toHaveValue("");
    expect(screen.queryByRole("button", { name: "Add calendar" })).not.toBeInTheDocument();
  });

  it("fills in iCloud's address, and takes the choice's name when the calendar has none", async () => {
    const { user, sent, onAdded } = renderPanel({
      check: () => jsonResponse(200, { ...OK, names: [], events: [] }),
      create: () => jsonResponse(200, { source_id: "c", name: "iCloud calendar", replaced: true }),
    });
    await user.click(screen.getByRole("radio", { name: "iCloud" }));
    await user.type(screen.getByLabelText("Apple Account email"), "anna@example.org");
    await user.type(screen.getByLabelText("App-specific password"), "abcd-efgh");
    await user.click(checkButton());

    expect(await screen.findByText("Nothing in the next 14 days.")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveValue("iCloud calendar");
    await user.click(screen.getByRole("button", { name: "Add calendar" }));

    await waitFor(() => expect(onAdded).toHaveBeenCalledWith("Login updated. Lumogis is reading it now."));
    expect(sent[0].body).toEqual({
      access: {
        kind: "login",
        base_url: "https://caldav.icloud.com",
        username: "anna@example.org",
        password: "abcd-efgh",
      },
    });
  });

  it("hides the result when a field changes, so that it is checked again", async () => {
    const { user, sent } = renderPanel();
    await user.type(screen.getByLabelText("Private link"), "https://c.example/x.ics");
    await user.click(checkButton());
    await screen.findByRole("button", { name: "Add calendar" });

    await user.type(screen.getByLabelText("Private link"), "x");

    expect(screen.queryByRole("button", { name: "Add calendar" })).not.toBeInTheDocument();
    expect(screen.queryByText("Found Family.")).not.toBeInTheDocument();
    await user.click(checkButton());
    await screen.findByRole("button", { name: "Add calendar" });
    expect(sent).toHaveLength(2);
  });

  it.each([
    ["Google", "credential", "Lumogis can't sign in. Check the username and password."],
    ["Google", "link_gone", "This link doesn't work. It may have been reset, or a part is missing. Copy it again."],
    ["Google", "not_a_calendar", "There is an answer, but no calendar. Copy the private iCal link, not the address of the page."],
    ["Google", "address_refused", "Lumogis can't use this address."],
    ["Google", "network", "Lumogis couldn't reach it. Try again in a moment."],
    ["Google", "too_large", "This calendar is too large to read by link."],
    ["Google", "poll_failed", "Lumogis got no calendar from this address. Check it, or try again in a moment."],
    ["iCloud", "credential", "Lumogis can't sign in. Check the username and password. Use an app-specific password."],
    ["Another calendar, by login (CalDAV)", "not_a_calendar", "There is no calendar at this address."],
  ])("%s: says what %s means and offers no Add", async (choice, code, sentence) => {
    const { user } = renderPanel({
      check: () => jsonResponse(200, { ok: false, error: code, names: [], events: [], unreadable: 0 }),
    });
    await user.click(screen.getByRole("radio", { name: choice }));
    for (const label of ["Private link", "Server address", "Username", "Password", "Apple Account email", "App-specific password"]) {
      const field = screen.queryByLabelText(label);
      if (field) await user.type(field, "value");
    }
    await user.click(checkButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
    expect(screen.queryByRole("button", { name: "Add calendar" })).not.toBeInTheDocument();
  });

  it.each([
    [429, { code: "rate_limited" }, "Too many attempts. Wait a minute and try again."],
    [422, { code: "source_cap_reached" }, "You've reached your source limit."],
    [422, { code: "link_gone" }, "This link doesn't work."],
    [500, { code: "could_not_save" }, "Lumogis couldn't save the calendar."],
    [500, "Traceback: secret words", "That didn't work."],
  ])("words a refused add (%i)", async (status, detail, sentence) => {
    const { user, onAdded } = renderPanel({ create: () => jsonResponse(status, { detail }) });
    await user.type(screen.getByLabelText("Private link"), "https://c.example/x.ics");
    await user.click(checkButton());
    await user.click(await screen.findByRole("button", { name: "Add calendar" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(sentence);
    expect(alert).not.toHaveTextContent("Traceback");
    expect(onAdded).not.toHaveBeenCalled();
  });
});
