// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The reminder routes as the page and the form see them (LUM-1143). Answers are what Core
// sends; the rules behind them are Core's and are tested there.

import { vi } from "vitest";

import type { Reminder, RemindersResponse } from "../../../src/api/reminders";
import { jsonResponse } from "../../helpers/jsonResponse";

export function reminder(over: Partial<Reminder> = {}): Reminder {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    text: "Call the plumber",
    date: "2027-01-01",
    time: "09:00",
    repeat: "none",
    every: 1,
    weekdays: [],
    timezone: "Australia/Brisbane",
    state: "coming_up",
    when: "Friday 1 January, 9:00 am, once",
    rings_at: "2026-12-31T23:00:00Z",
    due_at: null,
    snoozed_until: null,
    ...over,
  };
}

export interface Net {
  list: RemindersResponse;
  requests: Array<{ method: string; path: string; body: Record<string, unknown> | null }>;
  /** `"METHOD /path-after-reminders"` to a refusal. */
  refuse: Record<string, { status: number; code: string }>;
}

export function makeNet(over: Partial<RemindersResponse> = {}): Net {
  return {
    list: { due: [], coming_up: [], paused: [], can_ring: true, ...over },
    requests: [],
    refuse: {},
  };
}

export function fetchFor(net: Net) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const path = new URL(String(input), "http://x").pathname;
    const method = init?.method ?? "GET";
    if (path.includes("/auth/refresh")) {
      return jsonResponse(200, { access_token: "ax", token_type: "bearer", expires_in: 900, user: { id: "u1", email: "a@b.c", role: "user" } });
    }
    if (path.includes("/auth/me")) return jsonResponse(200, { id: "u1", email: "a@b.c", role: "user" });
    const rest = path.replace("/api/v1/me/reminders", "");
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null;
    net.requests.push({ method, path: rest, body });
    const refusal = net.refuse[`${method} ${rest}`];
    if (refusal) return jsonResponse(refusal.status, { detail: { code: refusal.code } });
    if (method === "GET") return jsonResponse(200, net.list);
    if (method === "DELETE" || rest.endsWith("/done")) return new Response(null, { status: 204 });
    return jsonResponse(method === "POST" && rest === "" ? 201 : 200, reminder());
  });
}

export const writes = (net: Net) => net.requests.filter((r) => r.method !== "GET");
