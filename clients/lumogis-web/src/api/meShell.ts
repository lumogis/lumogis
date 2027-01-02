// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What the navigation shell shows (LUM-993 Decision 17): one read-only call,
// GET /api/v1/me/shell. Until it answers, or if it fails, `useShellState`
// returns undefined and optional items stay hidden (Approvals, the microphone).

import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

import { useAuth } from "../auth/AuthProvider";
import type { ApiClient } from "./client";

export interface MeShellState {
  email_connected: boolean;
  can_act: boolean;
  pending_approvals: number;
  voice_available: boolean;
  /**
   * LUM-1042: spoken answers can use the household's own voice (a text-to-speech backend and
   * its voice model). Optional, read as `=== true`: older servers and mocks may omit it. The
   * page reads this hand-written type; the generated `MeShellState` marks the field required
   * and is not used for the shell.
   */
  home_voice_available?: boolean;
  online_ai_allowed: boolean;
  knowledge_graph_on: boolean;
  /** Web search is turned on and this member's privacy level allows online lookups (LUM-56). */
  web_search_available: boolean;
  /** LUM-48: web search is on for this member and a tested model at home can do deep research. */
  research_available?: boolean;
  /** The user has at least one calendar. */
  calendar_on: boolean;
  /** The user has at least one feed or web-page source (LUM-1061). */
  feeds_on: boolean;
  /** The user has at least one Paperless source (LUM-1061). */
  paperless_on: boolean;
  /** An admin linked this member to their phone and voiceprint (LUM-1111). Older servers omit it. */
  speaker_linked?: boolean;
  /** Home Assistant is connected, so there are shared lists (LUM-1198). Older servers omit it. */
  lists_available?: boolean;
  /** AI apps can connect to this Lumogis (LUM-1192). Read as `=== true`: older servers omit it. */
  connected_apps_on?: boolean;
  /**
   * How many email (IMAP) sources the user has (LUM-1048). Older servers and mocks may
   * omit it: a missing count means "no value" on the Settings row, never "undefined".
   */
  mailbox_count: number;
  /** The signed-in user's display label (display name, else email local part) (LUM-1048). */
  account_label: string | null;
  /**
   * Names of the other people who can see Family (LUM-893). Null when Lumogis
   * could not read them; older servers omit it.
   */
  family_with?: string[] | null;
}

/** Shell state with its load status: Settings tells "loading" from "failed" (LUM-1061). */
export type ShellQuery =
  | { state: "loading" }
  | { state: "error" }
  | { state: "ready"; flags: MeShellState };

export const ME_SHELL_QUERY_KEY = ["me", "shell"] as const;

export function fetchMeShell(client: ApiClient): Promise<MeShellState> {
  return client.getJson<MeShellState>("/api/v1/me/shell");
}

const REFRESH_EVENT = "lumogis:shell-refresh";

/**
 * Ask the shell to re-read its state now, for example after the user approved
 * the last waiting item, so the Approvals count does not lag by up to a minute.
 * An event rather than a query-client call: pages that use this may render
 * without a QueryClientProvider (their tests do).
 */
export function refreshShellState(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(REFRESH_EVENT));
}

export function useShellState(): MeShellState | undefined {
  const q = useShellQueryResult();
  return q.data;
}

/** The same query as `useShellState`, with its status (LUM-1061: Settings rows). */
export function useShellQuery(): ShellQuery {
  const q = useShellQueryResult();
  if (q.data !== undefined) return { state: "ready", flags: q.data };
  if (q.isError) return { state: "error" };
  return { state: "loading" };
}

function useShellQueryResult() {
  const { client } = useAuth();
  const q = useQuery({
    queryKey: ME_SHELL_QUERY_KEY,
    queryFn: () => fetchMeShell(client),
    staleTime: 60_000,
    refetchOnWindowFocus: true,
  });
  const { refetch } = q;
  useEffect(() => {
    const onRefresh = () => void refetch();
    window.addEventListener(REFRESH_EVENT, onRefresh);
    return () => window.removeEventListener(REFRESH_EVENT, onRefresh);
  }, [refetch]);
  return q;
}
