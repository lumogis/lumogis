// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Whether Core saved a turn whose first chunk this page never read (LUM-1191).

import { ApiError, type ApiClient } from "../../api/client";
import { getConversation } from "../../api/conversations";

/**
 * `absent`: the chat is there without the question. `gone`: there is no such chat (never made,
 * or deleted). `unknown`: it could not be read.
 */
export type TurnLook = "saved" | "absent" | "gone" | "signed-out" | "unknown";

/** While the request may still be on its way, a question that is not there is looked for twice. */
const SECOND_LOOK_MS = 1500;
/** A read that takes longer counts as `unknown`, so words and files are not kept away. */
const LOOK_TIMEOUT_MS = 5000;

/** Never throws. */
export async function lookForTurn(
  client: ApiClient,
  chatId: string,
  userMessageId: string,
  onItsWay = true,
): Promise<TurnLook> {
  let seen: TurnLook = "unknown";
  for (let look = 0; look < (onItsWay ? 2 : 1); look++) {
    if (look > 0) await new Promise((r) => setTimeout(r, SECOND_LOOK_MS));
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), LOOK_TIMEOUT_MS);
    try {
      const chat = await getConversation(client, chatId, stop.signal);
      if (chat.messages.some((m) => m.message_id === userMessageId)) return "saved";
      seen = "absent";
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return "signed-out";
      if (!(err instanceof ApiError && err.status === 404)) return "unknown";
      seen = "gone";
    } finally {
      clearTimeout(timer);
    }
  }
  return seen;
}
