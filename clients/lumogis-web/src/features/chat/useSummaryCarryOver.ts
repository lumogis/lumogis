// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Start a new chat with a summary" (LUM-1013): ask Core to summarise the chat,
// wait for it, fetch the summary-only seed, and hand the seed to the page, which
// opens the new chat. A small state machine with no UI, so it can be tested with
// fake timers.
//
//   start(): working
//     summarise -> empty        -> onPlainNewChat()          (nothing to carry over)
//               -> unavailable  -> state "unavailable"       (no local summary model)
//               -> up_to_date   -> continue
//               -> queued/pending -> poll every 3 s, at most 60 times (180 s):
//                    up_to_date -> continue; pending -> wait; unavailable -> "unavailable";
//                    a second `queued` (the job died and was queued again) -> "failed";
//                    timeout -> "failed"
//     continue: POST /continue {summary_only: true} -> onSeed(seed); any error (409
//               `summary_not_ready` included) -> "failed"
//
// `failed` keeps the button usable: start() again finds a summary that finished late.
// Everything stops, with no state update, when the chat changes or the page goes away.

import { useCallback, useEffect, useRef, useState } from "react";

import type { ChatMessageDTO } from "../../api/chat";
import type { ApiClient } from "../../api/client";
import { continueConversation, requestChatSummary, type ChatSummaryStatus } from "../../api/conversations";

export type CarryOverState = "idle" | "working" | "failed" | "unavailable";

export const SUMMARY_POLL_MS = 3000;
export const SUMMARY_MAX_POLLS = 60;

export interface SummaryCarryOver {
  state: CarryOverState;
  start(): void;
}

export function useSummaryCarryOver(
  client: ApiClient,
  conversationId: string | undefined,
  onSeed: (seed: ChatMessageDTO[]) => void,
  onPlainNewChat: () => void,
): SummaryCarryOver {
  const [state, setState] = useState<CarryOverState>("idle");
  // Bumped to cancel whatever run is going: on chat change, unmount and each new start().
  const generation = useRef(0);
  const onSeedRef = useRef(onSeed);
  const onPlainRef = useRef(onPlainNewChat);
  onSeedRef.current = onSeed;
  onPlainRef.current = onPlainNewChat;

  useEffect(() => {
    setState("idle");
    return () => {
      generation.current += 1;
    };
  }, [conversationId]);

  const start = useCallback((): void => {
    if (conversationId === undefined) return;
    const run = ++generation.current;
    const alive = (): boolean => generation.current === run;
    setState("working");

    const finish = (next: CarryOverState): void => {
      if (alive()) setState(next);
    };

    const carryOver = async (): Promise<void> => {
      try {
        const res = await continueConversation(client, conversationId, { summary_only: true });
        if (!alive()) return;
        setState("idle");
        onSeedRef.current(res.seed_messages);
      } catch {
        finish("failed");
      }
    };

    void (async () => {
      let status: ChatSummaryStatus;
      try {
        status = (await requestChatSummary(client, conversationId)).status;
      } catch {
        finish("failed");
        return;
      }
      if (!alive()) return;
      if (status === "empty") {
        setState("idle");
        onPlainRef.current();
        return;
      }
      if (status === "unavailable") return finish("unavailable");
      if (status === "up_to_date") return carryOver();

      let queued = status === "queued" ? 1 : 0;
      for (let polls = 0; polls < SUMMARY_MAX_POLLS; polls += 1) {
        await new Promise<void>((resolve) => window.setTimeout(resolve, SUMMARY_POLL_MS));
        if (!alive()) return;
        try {
          status = (await requestChatSummary(client, conversationId)).status;
        } catch {
          return finish("failed");
        }
        if (!alive()) return;
        if (status === "up_to_date") return carryOver();
        if (status === "unavailable") return finish("unavailable");
        if (status === "empty") {
          setState("idle");
          onPlainRef.current();
          return;
        }
        if (status === "queued") {
          queued += 1;
          if (queued > 1) return finish("failed");
        }
      }
      finish("failed");
    })();
  }, [client, conversationId]);

  return { state, start };
}
