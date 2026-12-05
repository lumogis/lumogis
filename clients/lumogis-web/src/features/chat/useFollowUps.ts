// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1041 — the one in-flight follow-up request and the suggestions for the latest
// answer, in page state only (never stored). Every failure, abort included, shows
// nothing: no error text, no toast, no announcement.

import { useCallback, useEffect, useRef, useState } from "react";

import { postChatFollowUps } from "../../api/chatFollowUps";
import type { ApiClient } from "../../api/client";

export interface FollowUpsRequest {
  rowId: string;
  model: string;
  question: string;
  answer: string;
}

export interface UseFollowUps {
  suggestionsFor(rowId: string): string[] | null;
  request(args: FollowUpsRequest): void;
  /** Abort the in-flight request; suggestions already shown stay. */
  cancel(): void;
  /** Abort and hide. */
  clear(): void;
}

export function useFollowUps({ client, enabled }: { client: ApiClient; enabled: boolean }): UseFollowUps {
  const [state, setState] = useState<{ rowId: string; items: string[] } | null>(null);
  const ctrlRef = useRef<AbortController | null>(null);
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const clientRef = useRef(client);
  clientRef.current = client;

  const cancel = useCallback(() => {
    ctrlRef.current?.abort();
    ctrlRef.current = null;
  }, []);

  const clear = useCallback(() => {
    cancel();
    setState(null);
  }, [cancel]);

  const request = useCallback(({ rowId, model, question, answer }: FollowUpsRequest) => {
    // Off means no request at all.
    if (!enabledRef.current) return;
    ctrlRef.current?.abort();
    const ctrl = new AbortController();
    ctrlRef.current = ctrl;
    postChatFollowUps(clientRef.current, { model, question, answer }, ctrl.signal).then(
      (items) => {
        if (ctrl.signal.aborted) return;
        if (ctrlRef.current === ctrl) ctrlRef.current = null;
        if (items.length > 0) setState({ rowId, items });
      },
      () => {
        /* abort, network, 4xx/5xx: show nothing */
        if (ctrlRef.current === ctrl) ctrlRef.current = null;
      },
    );
  }, []);

  const suggestionsFor = useCallback(
    (rowId: string): string[] | null => (state && state.rowId === rowId ? state.items : null),
    [state],
  );

  useEffect(() => {
    if (!enabled) clear();
  }, [enabled, clear]);

  // Unmount: abort.
  useEffect(() => () => ctrlRef.current?.abort(), []);

  return { suggestionsFor, request, cancel, clear };
}
