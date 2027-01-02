// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Pure helpers for a temporary chat's thread (LUM-1014). The thread is a list of
// `InFlightTurn`s that Core never saves (`assistantMessageId` stays null, a turn's key is
// its client-minted `userMessageId`). No network, no React.

import { ANSWERED_BY_CORE, type ChatMessageDTO } from "../../api/chat";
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

/**
 * An answer a model here wrote. Under Core's name that is a prepared card, or words about a
 * text that was read for one (they carry a step); reminder and list lines are not.
 */
function writtenAtHome(t: InFlightTurn): boolean {
  if (t.route?.path !== "local") return false;
  if ((t.model ?? t.route.model) !== ANSWERED_BY_CORE) return true;
  return t.proposal !== undefined || (t.steps?.some((s) => s.tool !== "lists") ?? false);
}

/**
 * Does the history of `turns` hold an answer written on this computer, or one asked with
 * names hidden? Core's own lines (a reminder, a list) are no model's answer. Core is told,
 * because it saves nothing of a temporary chat and can't see this itself.
 */
export function historyFromHome(turns: readonly InFlightTurn[]): boolean {
  return turns.some(
    (t) =>
      (t.state === "complete" || t.state === "aborted") &&
      t.text.trim() !== "" &&
      (t.route?.path === "cleaned" || writtenAtHome(t)),
  );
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
