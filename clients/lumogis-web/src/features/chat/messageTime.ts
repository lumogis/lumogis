// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The time under a chat message (LUM-1047): a short 24-hour clock that grows with age.
// Always 24-hour; month and weekday names are en-GB, the house format of `formatDateTime`
// (LUM-993), so chat and documents print the same "17 Nov" in an English UI. Days are
// compared as calendar days in the browser's time zone, not as 24-hour periods.
//
//   today            18:03
//   2-6 days back    Wed 18:03   (yesterday too)
//   this year        10 Nov, 18:03
//   another year     24 Nov 2025, 18:03   (formatDateTime)

import { formatDateTime } from "../../util/formatTimestamp";

const DAY_MS = 86_400_000;

// Formatters are built once: a long chat formats hundreds of times per render.
const CLOCK = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const WEEKDAY = new Intl.DateTimeFormat("en-GB", { weekday: "short" });
const DAY_MONTH = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

function clock(d: Date): string {
  return CLOCK.format(d);
}

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

/** `label` for the header, `full` (a complete date and time) for the tooltip. */
export function formatMessageTime(ms: number, now: number): { label: string; full: string } {
  const d = new Date(ms);
  const iso = d.toISOString();
  const full = formatDateTime(iso);
  const today = new Date(now);
  const daysBack = Math.round((startOfDay(today) - startOfDay(d)) / DAY_MS);
  if (daysBack <= 0) return { label: clock(d), full };
  if (daysBack <= 6) {
    return { label: `${WEEKDAY.format(d)} ${clock(d)}`, full };
  }
  if (d.getFullYear() === today.getFullYear()) {
    return { label: `${DAY_MONTH.format(d)}, ${clock(d)}`, full };
  }
  return { label: full, full };
}
