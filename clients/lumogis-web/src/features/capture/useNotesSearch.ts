// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The notes search (LUM-977 step 3): the server searches all of the member's notes by part of a
// word; the notes kept on this device are filtered here, which is all there is offline.

import { keepPreviousData, useInfiniteQuery } from "@tanstack/react-query";

import { listCaptures } from "../../api/captures";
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

/** The same fields the server searches, as far as this device has them (no transcripts). */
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
