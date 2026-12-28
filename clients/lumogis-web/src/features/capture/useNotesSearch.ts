// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The notes search (LUM-977 step 3): the server searches all of the member's notes by part of a
// word; the notes kept on this device are filtered here, which is all there is offline.

import { keepPreviousData, useInfiniteQuery, type InfiniteData } from "@tanstack/react-query";

import { listCaptures, type CaptureListItem, type CaptureListResponse } from "../../api/captures";
import type { ApiClient } from "../../api/client";
import type { DeviceNote } from "../../pwa/captureOutbox";
import { applyDisplayRule } from "./noteSummary";
import { NOTES_PAGE_SIZE, NOTES_SEARCH_KEY } from "./useNotesList";

export const MIN_SEARCH_CHARS = 2;
export const MAX_SEARCH_CHARS = 200;

/** The words to search for, or `""` when there are too few (counted as the server counts). */
export function searchTerm(raw: string | null): string {
  const t = (raw ?? "").replaceAll("\u0000", "").trim().slice(0, MAX_SEARCH_CHARS);
  return [...t].length >= MIN_SEARCH_CHARS ? t : "";
}

/** The same fields the server searches, as far as this device has them (no transcripts, no saved pages). */
export function matchesDeviceNote(row: DeviceNote, q: string): boolean {
  const f = applyDisplayRule(row, null);
  const needle = q.toLowerCase();
  return [f.title, f.text, f.url ?? ""].some((v) => v.toLowerCase().includes(needle));
}

export function useNotesSearch(client: ApiClient, q: string) {
  return useInfiniteQuery({
    queryKey: [...NOTES_SEARCH_KEY, q],
    queryFn: ({ pageParam }) =>
      listCaptures(client, { limit: NOTES_PAGE_SIZE, offset: pageParam, q }),
    initialPageParam: 0,
    getNextPageParam: (last, all) => {
      const loaded = all.reduce((n, p) => n + p.captures.length, 0);
      return loaded < last.total && last.captures.length > 0 ? loaded : undefined;
    },
    enabled: q !== "",
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });
}

/** The parts of a notes search query `noteSearchView` reads. */
export interface NoteSearchQueryState {
  data?: InfiniteData<CaptureListResponse, unknown>;
  fetchStatus: "fetching" | "paused" | "idle";
  isError: boolean;
  isSuccess: boolean;
  isPlaceholderData: boolean;
}

export interface NoteSearchView {
  /** Offline, or the query is paused: only this device's notes are searched. */
  offline: boolean;
  /** The server's matches (none offline or after a failure). */
  found: CaptureListItem[];
  /** This device's notes that match, and the unsent edits of found notes. */
  deviceMatches: DeviceNote[];
  /** The server search failed while online. */
  failed: boolean;
  /** The search has answered (or there is nothing to wait for). */
  settled: boolean;
}

/**
 * What a notes search shows (the Notes page and the Search page's Notes group): the server's
 * matches, plus this device's matching notes and the unsent edits of matched ones. Offline (or
 * after a failed search) only this device's notes are searched.
 */
export function noteSearchView({
  q,
  online,
  search,
  devicePending,
}: {
  q: string;
  online: boolean;
  search: NoteSearchQueryState;
  devicePending: DeviceNote[];
}): NoteSearchView {
  const offline = !online || (q !== "" && search.fetchStatus === "paused");
  const found = q && !offline ? (search.data?.pages.flatMap((p) => p.captures) ?? []) : [];
  const foundIds = new Set(found.map((c) => c.id));
  const deviceMatches = q
    ? devicePending.filter(
        (r) => matchesDeviceNote(r, q) || (!!r.server_capture_id && foundIds.has(r.server_capture_id)),
      )
    : [];
  const failed = !!q && !offline && search.isError;
  const settled = offline || (search.isSuccess && !search.isPlaceholderData);
  return { offline, found, deviceMatches, failed, settled };
}
