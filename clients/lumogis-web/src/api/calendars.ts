// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Checking and adding a calendar. Listing, pausing, reading now and removing are
// the `/sources` calls in `sources.ts`.
import type { ApiClient } from "./client";
import type { components } from "./generated/openapi";

export type CalendarAccess =
  | components["schemas"]["CalendarLink"]
  | components["schemas"]["CalendarLogin"];
export type CalendarCheck = components["schemas"]["CalendarCheckResponse"];
export type CalendarCreated = components["schemas"]["CalendarCreated"];

export function checkCalendar(client: ApiClient, access: CalendarAccess): Promise<CalendarCheck> {
  return client.postJson("/api/v1/me/calendars/check", { access });
}

/** `replaces`: the calendar that gets this link or login and keeps its name and appointments. */
export function addCalendar(
  client: ApiClient,
  access: CalendarAccess,
  name: string,
  replaces?: string,
): Promise<CalendarCreated> {
  return client.postJson("/api/v1/me/calendars", { access, name, replaces });
}
