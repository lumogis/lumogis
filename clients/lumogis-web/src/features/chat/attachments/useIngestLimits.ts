// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What both file pickers (the chat's paperclip and the Library's Choose files) may
// offer, from Core (LUM-1017): one source, so the browser and the server agree. It goes
// through the session's query client, so a sign-out wipes it with the rest. When the
// call fails the pickers fall back to the server's own checks.

import { useQuery } from "@tanstack/react-query";

import { getIngestLimits, type IngestLimits } from "../../../api/chatAttachments";
import type { ApiClient } from "../../../api/client";

export const ingestLimitsQueryKey = ["ingest", "limits"] as const;

/** The limits, or `null` while loading or when the call failed. */
export function useIngestLimits(client: ApiClient): IngestLimits | null {
  const q = useQuery({
    queryKey: ingestLimitsQueryKey,
    queryFn: ({ signal }) => getIngestLimits(client, signal),
    staleTime: 10 * 60_000,
    retry: false,
  });
  return q.data ?? null;
}

/**
 * The `accept` value for a file input: every type Core reads, or `undefined` to let Core decide.
 * `only: "images"` (LUM-1048, the Add sheet's Camera and Photos) gives the photo types only.
 */
export function acceptFromLimits(
  limits: IngestLimits | null,
  opts: { photos: boolean; only?: "images" },
): string | undefined {
  if (limits === null) return undefined;
  const parts = opts.only === "images" ? [] : [...limits.document_extensions];
  if (opts.photos || opts.only === "images") parts.push(...limits.image_extensions, ...limits.image_mime_types);
  return parts.length > 0 ? parts.join(",") : undefined;
}
