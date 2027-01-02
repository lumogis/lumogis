// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The short reminder form (LUM-1143): what it sends for each repeat, and its refusals.

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../../src/api/client";
import { createReminder } from "../../../src/api/reminders";
import { ReminderForm, type ReminderFormProps } from "../../../src/features/reminders/ReminderForm";

function show(over: Partial<ReminderFormProps> = {}) {
  const onSubmit = vi.fn(async (_draft: unknown) => undefined);
  render(<ReminderForm submitLabel="Set reminder" onSubmit={onSubmit} {...over} />);
  return onSubmit;
}

async function choose(label: string) {
  await userEvent.click(screen.getByRole("combobox", { name: "Repeat" }));
  await userEvent.click(await screen.findByRole("option", { name: label }));
}

const submit = () => userEvent.click(screen.getByRole("button", { name: "Set reminder" }));

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("ReminderForm", () => {
  it("starts as tomorrow at 9, once", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 11, 31, 14, 20));
    const onSubmit = show();
    expect(screen.getByLabelText("Date")).toHaveValue("2027-01-01");
    expect(screen.getByLabelText("Time")).toHaveValue("09:00");
    expect(screen.getByRole("button", { name: "Set reminder" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("What"), "  Call the plumber  ");
    await submit();
    expect(onSubmit).toHaveBeenCalledWith({ text: "Call the plumber", date: "2027-01-01", time: "09:00", repeat: "none", every: 1, weekdays: [] });
  });

  it("sends Weekdays as a week rule with Monday to Friday", async () => {
    const onSubmit = show({ initial: { text: "Pills" } });
    await choose("Weekdays");
    expect(screen.queryByRole("group", { name: "Days" })).toBeNull();
    await submit();
    expect(onSubmit.mock.calls[0]![0]).toMatchObject({ repeat: "week", every: 1, weekdays: ["mon", "tue", "wed", "thu", "fri"] });
  });

  it("asks for the days and the number of weeks for Weekly", async () => {
    const onSubmit = show({ initial: { text: "Bins" } });
    await choose("Weekly");
    const days = within(screen.getByRole("group", { name: "Days" }));
    expect(days.getAllByRole("button")).toHaveLength(7);
    await userEvent.click(days.getByRole("button", { name: "Tuesday" }));
    expect(days.getByRole("button", { name: "Tuesday" })).toHaveAttribute("aria-pressed", "true");
    const every = screen.getByLabelText("Every");
    await userEvent.clear(every);
    await userEvent.type(every, "2");
    await submit();
    expect(onSubmit.mock.calls[0]![0]).toMatchObject({ repeat: "week", every: 2, weekdays: ["tue"] });
  });

  it.each([
    ["Daily", "day", "day", "days"],
    ["Weekly", "week", "week", "weeks"],
    ["Monthly", "month", "month", "months"],
    ["Yearly", "year", "year", "years"],
  ])("takes a number for %s, with the unit's word", async (label, repeat, one, many) => {
    const onSubmit = show({ initial: { text: "Filter" } });
    await choose(label);
    expect(screen.getByText(one, { exact: true })).toBeInTheDocument();
    const every = screen.getByLabelText("Every");
    expect(every).toHaveValue(1);
    await userEvent.clear(every);
    await userEvent.type(every, "3");
    expect(screen.getByText(many, { exact: true })).toBeInTheDocument();
    await submit();
    expect(onSubmit.mock.calls[0]![0]).toMatchObject({ repeat, every: 3, weekdays: [] });
  });

  it.each(["Once", "Weekdays"])("takes no number for %s", (label) => {
    show({ initial: { text: "x", ...(label === "Weekdays" ? { repeat: "week" as const, weekdays: ["mon" as const, "tue" as const, "wed" as const, "thu" as const, "fri" as const] } : {}) } });
    expect(screen.getByRole("combobox", { name: "Repeat" })).toHaveTextContent(label);
    expect(screen.queryByLabelText("Every")).toBeNull();
  });

  it("puts the number back to 1 on another choice and keeps the days out", async () => {
    const onSubmit = show({ initial: { text: "Filter", repeat: "week", every: 3, weekdays: ["tue"] } });
    await choose("Monthly");
    expect(screen.getByLabelText("Every")).toHaveValue(1);
    await submit();
    expect(onSubmit.mock.calls[0]![0]).toMatchObject({ repeat: "month", every: 1, weekdays: [] });
  });

  it("does not save an empty number as 1, and names the unit", async () => {
    const onSubmit = show({ initial: { text: "Filter", repeat: "month", every: 3 } });
    const every = screen.getByLabelText("Every");
    expect(every).toHaveAccessibleDescription("months");
    await userEvent.clear(every);
    await submit();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("opens a saved every 3 months with the 3", () => {
    show({ initial: { text: "Filter", repeat: "month", every: 3 } });
    expect(screen.getByRole("combobox", { name: "Repeat" })).toHaveTextContent("Monthly");
    expect(screen.getByLabelText("Every")).toHaveValue(3);
    expect(screen.getByText("months", { exact: true })).toBeInTheDocument();
  });

  it.each([
    [{ repeat: "week" as const, weekdays: ["mon" as const, "tue" as const, "wed" as const, "thu" as const, "fri" as const] }, "Weekdays"],
    [{ repeat: "week" as const, every: 2, weekdays: ["mon" as const, "tue" as const, "wed" as const, "thu" as const, "fri" as const] }, "Weekly"],
    [{ repeat: "month" as const }, "Monthly"],
  ])("fills in the repeat of %o", (initial, label) => {
    show({ initial: { text: "x", ...initial } });
    expect(screen.getByRole("combobox", { name: "Repeat" })).toHaveTextContent(label);
  });

  it.each([
    ["in_the_past", "That time has passed. Choose another."],
    ["timezone_needed", "Lumogis doesn't know your time zone yet. Choose it under Settings, Notifications."],
  ])("says what %s means and keeps what was typed", async (code, words) => {
    show({ initial: { text: "Call" }, onSubmit: vi.fn(async () => Promise.reject(new ApiError(422, "", code))) });
    await submit();
    expect(await screen.findByRole("alert")).toHaveTextContent(words);
    expect(screen.getByLabelText("What")).toHaveValue("Call");
    expect(screen.getByRole("button", { name: "Set reminder" })).toBeEnabled();
  });

  it.each(["UTC", "Etc/UTC"])("sends no zone for a browser that hides it (%s)", async (zone) => {
    const resolved = Intl.DateTimeFormat().resolvedOptions();
    vi.spyOn(Intl.DateTimeFormat.prototype, "resolvedOptions").mockReturnValue({ ...resolved, timeZone: zone });
    const postJson = vi.fn(async () => ({}));
    await createReminder({ postJson } as never, "id", { text: "x", date: "2027-01-01", time: "09:00", repeat: "none", every: 1, weekdays: [] });
    expect(postJson).toHaveBeenCalledWith("/api/v1/me/reminders", expect.objectContaining({ timezone: null }));
  });
});
