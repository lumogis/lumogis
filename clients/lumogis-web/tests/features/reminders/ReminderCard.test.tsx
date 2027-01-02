// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1143 — the states of the chat card: a suggestion, the form, set, and a refusal.

import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatReminderCard } from "../../../src/api/chat";
import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ReminderCard } from "../../../src/features/reminders/ReminderCard";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { fetchFor, makeNet, reminder, writes, type Net } from "./fakeReminders";

const DRAFT: ChatReminderCard = {
  kind: "draft",
  id: "33333333-3333-4333-8333-333333333333",
  text: "Water the plants",
  date: "2027-01-01",
  time: "09:00",
  repeat: "week",
  every: 2,
  weekdays: ["fri"],
  timezone: "Australia/Brisbane",
  when: "every 2 weeks on Friday at 9:00 am, next on Friday 1 January",
  unsure: false,
};

function open(net: Net, card: ChatReminderCard = DRAFT): void {
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: fetchFor(net) as unknown as typeof fetch });
  renderWithRouter(
    <AuthProvider client={client} tokens={tokens}>
      <ReminderCard card={card} />
    </AuthProvider>,
  );
}

beforeEach(() => seedSignedInDevice("u1"));
afterEach(() => vi.restoreAllMocks());

describe("ReminderCard", () => {
  it("shows what was read and saves it as read", async () => {
    const net = makeNet();
    open(net);
    expect(await screen.findByText(DRAFT.when)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Set reminder" }));
    expect(await screen.findByText(/^Set\./)).toBeInTheDocument();
    expect(writes(net)[0]?.body).toMatchObject({ repeat: "week", every: 2, weekdays: ["fri"], timezone: "Australia/Brisbane" });
  });

  it("opens the form filled in on Change, and at once when the reading is unsure", async () => {
    open(makeNet());
    await userEvent.setup().click(await screen.findByRole("button", { name: "Change" }));
    expect(screen.getByLabelText("What")).toHaveValue("Water the plants");
    expect(screen.getByLabelText("Date")).toHaveValue("2027-01-01");
  });

  it("starts with the form when unsure", async () => {
    open(makeNet(), { ...DRAFT, unsure: true });
    expect(await screen.findByLabelText("What")).toHaveValue("Water the plants");
  });

  it("opens the form when the time has passed", async () => {
    const net = makeNet();
    net.refuse["POST "] = { status: 422, code: "in_the_past" };
    open(net);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Set reminder" }));
    expect(await screen.findByText("That time has passed. Choose another.")).toBeInTheDocument();
    expect(screen.getByLabelText("Time")).toHaveValue("09:00");
  });

  it("keeps the card and the button when saving fails", async () => {
    const net = makeNet();
    net.refuse["POST "] = { status: 503, code: "unavailable" };
    open(net);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Set reminder" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Set reminder" })).toBeEnabled();
  });

  it("shows a reminder that was already set from this card as set", async () => {
    const net = makeNet({ coming_up: [reminder({ id: DRAFT.id, text: "Water the roses", when: "changed since" })] });
    open(net, { ...DRAFT, unsure: true });
    expect(await screen.findByText(/Set\. changed since/)).toBeInTheDocument();
    expect(screen.getByText("Water the roses")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Set reminder" })).not.toBeInTheDocument();
  });

  it("says on the set card when nothing can ring", async () => {
    open(makeNet({ can_ring: false, coming_up: [reminder({ id: DRAFT.id })] }));
    expect(await screen.findByText(/^Set\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Turn on notifications" })).toHaveAttribute("href", "/settings/notifications");
  });

  it("says that a change was not taken when the reminder was saved first", async () => {
    const net = makeNet();
    net.refuse["POST "] = { status: 409, code: "already_saved" };
    open(net, { ...DRAFT, unsure: true });
    await screen.findByLabelText("What");
    // Saved by another device since the list was read.
    net.list.coming_up = [reminder({ id: DRAFT.id })];
    await userEvent.setup().click(screen.getByRole("button", { name: "Set reminder" }));
    expect(await screen.findByText(/^Set\./)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("already saved with other details");
  });

  it("says when there are no reminders", async () => {
    open(makeNet(), { kind: "list" });
    expect(await screen.findByText("You have no reminders.")).toBeInTheDocument();
  });
});
