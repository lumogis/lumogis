// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — the start-up AI model download, polled from the public setup status. One
// query key, so the setup page, the shell banner and the tour's Done step share one
// request per interval. Never polls once the download is ready (or does not apply).

import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";

import { getModelDownload, type ModelDownload } from "../../api/setup";

export const MODEL_DOWNLOAD_QUERY_KEY = ["setup", "models"] as const;

const ACTIVE_POLL_MS = 2000;
const FAILED_POLL_MS = 30_000;

export function modelDownloadRefetchInterval(data: ModelDownload | null | undefined): number | false {
  if (data === undefined) return ACTIVE_POLL_MS;
  if (data === null) return false;
  if (data.state === "ready") return false;
  if (data.state === "failed") return FAILED_POLL_MS;
  return ACTIVE_POLL_MS;
}

/** Settled for good once ready or not applicable; otherwise always refetch. */
function settled(data: ModelDownload | null | undefined): boolean {
  return data === null || data?.state === "ready";
}

export function useModelDownload(): ModelDownload | null {
  // A failed fetch (a blip, a timeout) answers null; while a download was running keep the
  // last known state and keep polling, instead of dropping the notice.
  const last = useRef<ModelDownload | null>(null);
  const query = useQuery<ModelDownload | null>({
    queryKey: MODEL_DOWNLOAD_QUERY_KEY,
    queryFn: async () => {
      const next = await getModelDownload();
      if (next === null && last.current !== null && last.current.state !== "ready") {
        return last.current;
      }
      return next;
    },
    refetchInterval: (q) => modelDownloadRefetchInterval(q.state.data),
    staleTime: (q) => (settled(q.state.data) ? Infinity : 0),
    refetchOnWindowFocus: (q) => !settled(q.state.data),
    retry: false,
  });
  last.current = query.data ?? null;
  return query.data ?? null;
}
