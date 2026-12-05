// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Pure helpers for a temporary chat's thread (LUM-1014). The thread is a list of
// `InFlightTurn`s that Core never saves (`assistantMessageId` stays null, a turn's key is
// its client-minted `userMessageId`). No network, no React.

import type { ChatMessageDTO } from "../../api/chat";
import type { InFlightTurn } from "./chatTurn";
import { MAX_WIRE_MESSAGES } from "./chatTurn";
import { sourceLabels, type ExportMessage } from "./exportChat";

/**
 * What the next request sends as history: each turn whose answer finished (`complete`, or
 * `aborted` with text) as a question and its answer. Turns in `error`, `unsent` or `streaming`
 * and blank answers add nothing. The newest `MAX_WIRE_MESSAGES - 1` entries are kept, so there
 * is room for the new question.
 */
export function wireHistory(turns: readonly InFlightTurn[]): ChatMessageDTO[] {
  const out: ChatMessageDTO[] = [];
  for (const t of turns) {
    if (t.state !== "complete" && t.state !== "aborted") continue;
    if (t.text.trim() === "") continue;
    out.push({ role: "user", content: t.question }, { role: "assistant", content: t.text });
  }
  const room = MAX_WIRE_MESSAGES - 1;
  return out.length > room ? out.slice(out.length - room) : out;
}

/** `kept`: the turns before the named one; `replaced`: it and everything after it. */
export function splitForReplace(
  turns: readonly InFlightTurn[],
  userMessageId: string,
): { kept: InFlightTurn[]; replaced: InFlightTurn[] } {
  const i = turns.findIndex((t) => t.userMessageId === userMessageId);
  if (i < 0) return { kept: [...turns], replaced: [] };
  return { kept: turns.slice(0, i), replaced: turns.slice(i) };
}

/** The thread as export rows. An `unsent` turn exports its question only. */
export function toExportMessages(turns: readonly InFlightTurn[]): ExportMessage[] {
  const out: ExportMessage[] = [];
  for (const t of turns) {
    out.push({
      role: "user",
      content: t.question,
      status: "complete",
      cutOff: false,
      sources: [],
      attachments: [],
    });
    if (t.state === "unsent") continue;
    out.push({
      role: "assistant",
      content: t.text,
      model: t.model ?? null,
      status: t.state === "aborted" ? "stopped" : t.state,
      cutOff: t.cutOff === true,
      sources: sourceLabels(t.sources),
      attachments: [],
    });
  }
  return out;
}
