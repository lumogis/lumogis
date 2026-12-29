// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The reminders page (LUM-1143): sections, row actions, the warning that nothing can ring.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { RemindersPage } from "../../../src/features/reminders/RemindersPage";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { fetchFor, makeNet, reminder, writes, type Net } from "./fakeReminders";

const DUE = reminder({ id: "d", text: "Take the medicine", state: "due", when: "Wednesday 30 December, 9:00 am", rings_at: null, due_at: "2026-12-29T23:00:00Z" });
const SOON = reminder({ id: "s" });
const SNOOZED = reminder({ id: "z", text: "Water the plants", snoozed_until: "2099-01-01T00:30:00Z", rings_at: "2098-12-31T21:00:00Z", due_at: "2026-12-29T23:00:00Z" });
const PAUSED = reminder({ id: "p", text: "Put the bins out", state: "paused", repeat: "week", weekdays: ["mon"], rings_at: null, when: "every Monday at 6:00 pm, next on Monday 4 January" });

function show(net: Net) {
  const client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchFor(net) as typeof fetch });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <AuthProvider client={client}>
        <MemoryRouter>
          <RemindersPage />
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

const section = async (name: string) => within(await screen.findByRole("region", { name }));

async function menu(name: string) {
  await userEvent.click(screen.getByRole("button", { name: `More actions for ${name}` }));
  return (await screen.findAllByRole("menuitem")).map((i) => i.textContent);
}

beforeEach(() => seedSignedInDevice("u1"));
afterEach(() => vi.restoreAllMocks());

describe("RemindersPage", () => {
  it("shows Due, Coming up and Paused, and leaves out empty sections", async () => {
    show(makeNet({ due: [DUE], coming_up: [SOON] }));
    const due = await section("Due");
    expect(due.getByText("Take the medicine")).toBeInTheDocument();
    expect(due.getByRole("button", { name: "Done" })).toBeInTheDocument();
    expect(due.getByRole("button", { name: "Snooze" })).toBeInTheDocument();
    const soon = await section("Coming up");
    expect(soon.getByText("Friday 1 January, 9:00 am, once")).toBeInTheDocument();
    expect(soon.queryByRole("button", { name: "Done" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Paused" })).toBeNull();
    expect(screen.queryByText(/can't ring/)).toBeNull();
  });

  it("says when there are none, and when nothing can ring", async () => {
    show(makeNet({ can_ring: false }));
    expect(await screen.findByText("No reminders yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Turn on notifications" })).toHaveAttribute("href", "/settings/notifications");
    expect(screen.getByRole("button", { name: "New reminder" })).toBeEnabled();
  });

  it("marks a due reminder done and snoozes it", async () => {
    const net = makeNet({ due: [DUE] });
    show(net);
    await userEvent.click(await screen.findByRole("button", { name: "Done" }));
    await waitFor(() => expect(writes(net)).toEqual([{ method: "POST", path: "/d/done", body: null }]));
    await userEvent.click(screen.getByRole("button", { name: "Snooze" }));
    expect((await screen.findAllByRole("menuitem")).map((i) => i.textContent)).toEqual(["10 minutes", "1 hour", "Tomorrow at 9"]);
    await userEvent.click(screen.getByRole("menuitem", { name: "1 hour" }));
    await waitFor(() => expect(writes(net)[1]).toEqual({ method: "POST", path: "/d/snooze", body: { snooze_for: "one_hour" } }));
  });

  it.each([
    ["a due one-time reminder", { due: [DUE] }, "Take the medicine", ["Delete"]],
    ["a due repeating reminder", { due: [{ ...DUE, repeat: "day" as const }] }, "Take the medicine", ["Pause", "Delete"]],
    ["a coming one", { coming_up: [SOON] }, "Call the plumber", ["Change", "Pause", "Delete"]],
    ["a paused one", { paused: [PAUSED] }, "Put the bins out", ["Change", "Delete"]],
  ])("has the right menu for %s", async (_name, list, text, items) => {
    show(makeNet(list));
    await screen.findByText(text);
    expect(await menu(text)).toEqual(items);
  });

  it("says until when a reminder is snoozed, and lets it be marked done", async () => {
    show(makeNet({ coming_up: [SNOOZED] }));
    expect(await screen.findByText("Snoozed until Thursday, 10:30 am")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Done" })).toBeInTheDocument();
  });

  it("asks before it deletes", async () => {
    const net = makeNet({ coming_up: [SOON] });
    show(net);
    await screen.findByText("Call the plumber");
    await menu("Call the plumber");
    await userEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(writes(net)).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete reminder" }));
    await waitFor(() => expect(writes(net)).toEqual([{ method: "DELETE", path: "/s", body: null }]));
  });

  it("opens the form when a paused reminder's time has passed", async () => {
    const net = makeNet({ paused: [PAUSED] });
    net.refuse["POST /p/resume"] = { status: 422, code: "in_the_past" };
    show(net);
    await userEvent.click(await screen.findByRole("button", { name: "Resume" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That time has passed. Choose another.");
    expect(screen.getByLabelText("What")).toHaveValue("Put the bins out");
  });

  it("resumes as it saves when the form was opened by a refused Resume", async () => {
    const net = makeNet({ paused: [PAUSED] });
    net.refuse["POST /p/resume"] = { status: 422, code: "in_the_past" };
    show(net);
    await userEvent.click(await screen.findByRole("button", { name: "Resume" }));
    await screen.findByLabelText("What");

    // Still refused: the form stays and says why.
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes(net).map((w) => w.method)).toEqual(["POST", "PUT", "POST"]));
    expect(screen.getByRole("alert")).toHaveTextContent("That time has passed. Choose another.");

    delete net.refuse["POST /p/resume"];
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByLabelText("What")).toBeNull());
    expect(writes(net).slice(-2).map((w) => `${w.method} ${w.path}`)).toEqual(["PUT /p", "POST /p/resume"]);
  });

  it("changes a reminder in place", async () => {
    const net = makeNet({ coming_up: [SOON] });
    show(net);
    await screen.findByText("Call the plumber");
    await menu("Call the plumber");
    await userEvent.click(screen.getByRole("menuitem", { name: "Change" }));
    const what = screen.getByLabelText("What");
    await userEvent.clear(what);
    await userEvent.type(what, "Ring the electrician");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes(net)).toHaveLength(1));
    expect(writes(net)[0]).toMatchObject({ method: "PUT", path: "/s", body: { text: "Ring the electrician", date: "2027-01-01", time: "09:00" } });
    await waitFor(() => expect(screen.queryByLabelText("What")).toBeNull());
  });

  it("sets a new reminder with one id, and closes the form", async () => {
    const net = makeNet();
    show(net);
    await userEvent.click(await screen.findByRole("button", { name: "New reminder" }));
    await userEvent.type(screen.getByLabelText("What"), "Call the plumber");
    await userEvent.click(screen.getByRole("button", { name: "Set reminder" }));
    await waitFor(() => expect(screen.queryByLabelText("What")).toBeNull());
    const [post] = writes(net);
    expect(post).toMatchObject({ method: "POST", path: "" });
    expect(post!.body!.id).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("keeps the form and says why when the new reminder was saved first", async () => {
    const net = makeNet();
    net.refuse["POST "] = { status: 409, code: "already_saved" };
    show(net);
    await userEvent.click(await screen.findByRole("button", { name: "New reminder" }));
    await userEvent.type(screen.getByLabelText("What"), "Call the plumber");
    await userEvent.click(screen.getByRole("button", { name: "Set reminder" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Change it in the list under Reminders.");
    expect(screen.getByLabelText("What")).toHaveValue("Call the plumber");
  });

  it("offers a retry when the list cannot be read", async () => {
    const net = makeNet();
    net.refuse["GET "] = { status: 500, code: "boom" };
    show(net);
    expect(await screen.findByText("Lumogis couldn't load your reminders.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});
