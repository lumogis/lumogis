// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Words and dates shared by the reminder page, the form and the chat card (LUM-1143).

import { describeError } from "@/copy/errors";

import { ApiError } from "../../api/client";

export const WEEKDAYS = [
  { key: "mon", short: "Mon", long: "Monday" },
  { key: "tue", short: "Tue", long: "Tuesday" },
  { key: "wed", short: "Wed", long: "Wednesday" },
  { key: "thu", short: "Thu", long: "Thursday" },
  { key: "fri", short: "Fri", long: "Friday" },
  { key: "sat", short: "Sat", long: "Saturday" },
  { key: "sun", short: "Sun", long: "Sunday" },
] as const;

export const IN_THE_PAST = "That time has passed. Choose another.";

const BY_CODE: Record<string, string> = {
  in_the_past: IN_THE_PAST,
  timezone_needed: "Lumogis doesn't know your time zone yet. Choose it under Settings, Notifications.",
  not_due: "This reminder is not due any more.",
  already_saved: "This reminder is already saved with other details. Change it in the list under Reminders.",
  not_found: "This reminder is gone.",
};

export function reminderErrorText(error: unknown): string {
  const code = error instanceof ApiError ? error.code : undefined;
  return (code && BY_CODE[code]) || describeError(error).message;
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

/** Tomorrow by this device's calendar, as `YYYY-MM-DD`. */
export function tomorrow(now: Date = new Date()): string {
  const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** "Snoozed until 10:30 am" in the reminder's zone, with the day when it is not today. */
export function snoozedUntil(iso: string, timeZone: string, now: Date = new Date()): string {
  const until = new Date(iso);
  const format = (at: Date, options: Intl.DateTimeFormatOptions) => {
    try {
      return new Intl.DateTimeFormat("en-US", { timeZone, ...options }).format(at);
    } catch {
      // A zone this browser doesn't know: show the device's own time.
      return new Intl.DateTimeFormat("en-US", options).format(at);
    }
  };
  const clock = format(until, { hour: "numeric", minute: "2-digit" }).replace(/\s?([AP])M$/, (_, x: string) => ` ${x.toLowerCase()}m`);
  const day = (at: Date) => format(at, { year: "numeric", month: "numeric", day: "numeric" });
  return day(until) === day(now)
    ? `Snoozed until ${clock}`
    : `Snoozed until ${format(until, { weekday: "long" })}, ${clock}`;
}
