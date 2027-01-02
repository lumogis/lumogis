// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The reads behind the Today page (LUM-950): the signed-in member's own day from
// /api/v1/me/today in three reads, and what is new this week from /api/v1/kg/new, so that
// one that is slow or fails holds up only its own part of the page.

import { useQuery } from "@tanstack/react-query";

import { useAuth } from "../auth/AuthProvider";
import { REMINDERS_QUERY_KEY } from "./reminders";
import type { components } from "./generated/openapi";

export type TodayResponse = components["schemas"]["TodayResponse"];
export type TodayAppointments = components["schemas"]["TodayAppointmentsResponse"];
export type TodayHouse = components["schemas"]["TodayHouseResponse"];
export type TodayNeed = components["schemas"]["TodayNeed"];
export type NewEntries = components["schemas"]["NewEntriesResponse"];
export type NewEntry = components["schemas"]["NewEntry"];

const BASE = "/api/v1/me/today";

// An answer is kept for a minute and focus doesn't read again, so reloading the page or
// switching tabs doesn't pile up calendar reads.
function useRead<T>(queryKey: readonly string[], path: string, refetchInterval?: number) {
  const { client } = useAuth();
  return useQuery({
    queryKey,
    queryFn: () => client.getJson<T>(path),
    refetchOnWindowFocus: false,
    staleTime: 60_000,
    refetchInterval,
  });
}

/** Reminders and email. The key starts like the reminders', so Done and snooze read it again. */
export const useToday = () => useRead<TodayResponse>([...REMINDERS_QUERY_KEY, "today"], BASE, 30_000);

export const useTodayAppointments = () =>
  useRead<TodayAppointments>(["me", "today", "appointments"], `${BASE}/appointments`);

export const useTodayHouse = () => useRead<TodayHouse>(["me", "today", "house"], `${BASE}/house`);

/** The key is under the entries', so a rename, merge, delete or Hide reads it again. */
export const useNewThisWeek = () => useRead<NewEntries>(["kg", "entities", "new"], "/api/v1/kg/new");
