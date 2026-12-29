// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// /api/v1/me/reminders (LUM-1143): the signed-in member's own reminders.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { UTC_NAMES } from "../features/me/useSaveBrowserTimezone";
import { useAuth } from "../auth/AuthProvider";
import { apiErrorFrom, type ApiClient } from "./client";
import type { components } from "./generated/openapi";

export type Reminder = components["schemas"]["ReminderOut"];
export type RemindersResponse = components["schemas"]["RemindersResponse"];
export type SnoozeFor = components["schemas"]["SnoozeRequest"]["snooze_for"];

/** What the member chooses; the browser's zone is added on the way out. */
export type ReminderDraft = Pick<Reminder, "text" | "date" | "time" | "repeat" | "every" | "weekdays">;

export const REMINDERS_QUERY_KEY = ["me", "reminders"] as const;

const BASE = "/api/v1/me/reminders";
const one = (id: string) => `${BASE}/${encodeURIComponent(id)}`;

/** `null` for a browser that hides its zone: the server must never take that as UTC. */
function browserZone(): string | null {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return zone && !UTC_NAMES.test(zone) ? zone : null;
}

function body(draft: ReminderDraft, timezone = browserZone()) {
  const { text, date, time, repeat, every, weekdays } = draft;
  return { text, date, time, repeat, every, weekdays, timezone };
}

export function fetchReminders(client: ApiClient): Promise<RemindersResponse> {
  return client.getJson<RemindersResponse>(BASE);
}

/**
 * `id` is made by the caller, so that a second press makes no second reminder. `timezone` is
 * the zone the date and time were read in, when that was not this browser.
 */
export function createReminder(
  client: ApiClient,
  id: string,
  draft: ReminderDraft,
  timezone?: string,
): Promise<Reminder> {
  return client.postJson<unknown, Reminder>(BASE, { id, ...body(draft, timezone) });
}

export function changeReminder(client: ApiClient, id: string, draft: ReminderDraft): Promise<Reminder> {
  return client.putJson<unknown, Reminder>(one(id), body(draft));
}

export function pauseReminder(client: ApiClient, id: string): Promise<Reminder> {
  return client.postJson<object, Reminder>(`${one(id)}/pause`, {});
}

export function resumeReminder(client: ApiClient, id: string): Promise<Reminder> {
  return client.postJson<object, Reminder>(`${one(id)}/resume`, {});
}

export function snoozeReminder(client: ApiClient, id: string, snoozeFor: SnoozeFor): Promise<Reminder> {
  return client.postJson<object, Reminder>(`${one(id)}/snooze`, { snooze_for: snoozeFor });
}

/** Answers 204, so there is no JSON to read. */
export async function finishReminder(client: ApiClient, id: string): Promise<void> {
  const res = await client.fetch(`${one(id)}/done`, { method: "POST" });
  if (!res.ok) throw await apiErrorFrom(res);
}

export function deleteReminder(client: ApiClient, id: string): Promise<void> {
  return client.delete(one(id));
}

export function useReminders() {
  const { client } = useAuth();
  return useQuery({
    queryKey: REMINDERS_QUERY_KEY,
    queryFn: () => fetchReminders(client),
    // A reminder comes due while the page is open.
    refetchInterval: 30_000,
    refetchOnWindowFocus: "always",
  });
}

/** A change to a reminder; the list is read again when it worked. */
export function useReminderMutation<TArgs, TOut>(fn: (client: ApiClient, args: TArgs) => Promise<TOut>) {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (args: TArgs) => fn(client, args),
    onSettled: () => queryClient.invalidateQueries({ queryKey: REMINDERS_QUERY_KEY }),
  });
}
