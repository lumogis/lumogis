// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Every sentence of the online preview (LUM-1127). "Names and numbers hidden", never "anonymous":
// the hiding can miss something, which is why the member reads the text first.

import type { CleanedLeftOut, LeftOutReason, StaysHomeReason } from "../../../api/cleanedChat";

/** The first question of a chat that continues an earlier one: Core does not take its summary. */
export type HomeReason = StaysHomeReason | "continued";

const STAYS_HOME: Record<HomeReason, string> = {
  health: "This looks like a health question, so it stays home. You can allow health questions in Settings → Privacy.",
  money_paper: "This looks like a payslip, bank or tax paper, so it stays home.",
  id_document: "This looks like an ID document, so it stays home.",
  too_long: "This is too long, or has too many names and numbers, to check. It stays home.",
  no_online_model: "No online model is ready right now.",
  cleaner_off: "Hiding names is switched off on this Lumogis, so nothing goes online.",
  cleaner_unavailable: "Lumogis can't hide names right now, so nothing goes online.",
  cleaner_busy: "Lumogis is busy hiding names in another question. Try again in a minute.",
  names_unavailable: "Lumogis couldn't look up your household's names, so nothing goes online.",
  labels_unavailable: "Lumogis can't tell what was hidden earlier in this chat, so this chat stays home.",
  check_failed: "Lumogis couldn't make sure that everything is hidden, so this stays home.",
  continued: "This chat continues an earlier one, so its first question stays home.",
};

export function staysHomeSentence(reason: HomeReason | null): string {
  return (reason !== null ? STAYS_HOME[reason] : undefined) ?? STAYS_HOME.check_failed;
}

const WORTH_ANOTHER_TRY: ReadonlySet<HomeReason> = new Set(["cleaner_unavailable", "cleaner_busy", "names_unavailable"]);

export function worthAnotherTry(reason: HomeReason | null): boolean {
  return reason !== null && WORTH_ANOTHER_TRY.has(reason);
}

const LEFT_OUT: Record<LeftOutReason, string> = {
  health: "it looks like health",
  money_paper: "it looks like a payslip, bank or tax paper",
  id_document: "it looks like an ID document",
  photo: "photos stay home",
  unsure: "Lumogis can't tell if it is private",
};

/** One line per document, and one per reason for earlier messages. */
export function leftOutLines(items: readonly CleanedLeftOut[]): string[] {
  const earlier = new Map<LeftOutReason, number>();
  const lines: string[] = [];
  for (const i of items) {
    if (i.kind === "earlier") earlier.set(i.reason, (earlier.get(i.reason) ?? 0) + 1);
    else lines.push(`${i.source ?? "A document"} stays home: ${LEFT_OUT[i.reason] ?? LEFT_OUT.unsure}.`);
  }
  for (const [reason, n] of earlier) {
    const why = LEFT_OUT[reason] ?? LEFT_OUT.unsure;
    lines.push(n === 1 ? `An earlier message stays home: ${why}.` : `${n} earlier messages stay home: ${why}.`);
  }
  return [...new Set(lines)];
}

/** "4 items hidden", "1 item hidden", "nothing hidden". */
export function hiddenCount(n: number): string {
  return n === 0 ? "nothing hidden" : n === 1 ? "1 item hidden" : `${n} items hidden`;
}

export const SWITCHED_OFF_COPY = "Online questions are switched off for you. Nothing was sent.";
const NEW_STARTS = "A new preview starts without the words you hid and the parts you left out.";
export const TOO_OLD_COPY = `This text was prepared too long ago. Nothing was sent. ${NEW_STARTS}`;
const NOT_SENT_COPY = `The text could not be sent. Nothing went online. Try again. ${NEW_STARTS}`;

/** Why an approved text was refused before it was sent; `null` for an error every chat knows. */
export function sendRefusedCopy(status: number, code: string): string | null {
  if (status === 403 || (status === 404 && code === "not_found")) return SWITCHED_OFF_COPY;
  if (code === "preview_not_found") return TOO_OLD_COPY;
  if (code === "cleaned_text_changed" || code === "already_sending" || code === "egress_blocked") return NOT_SENT_COPY;
  const home = /^stays_home_(.+)$/.exec(code)?.[1];
  if (home !== undefined) return staysHomeSentence(home as HomeReason);
  return null;
}

/** LUM-1128: a model with `subscription: true` in the model file is reached through another program. */
export const SUBSCRIPTION_NOTE =
  "This model is used through a subscription. The subscription's program adds text of its own, which Lumogis can't show here. It can include the account's email address.";
export const SUBSCRIPTION_SENT_NOTE =
  "This model was used through a subscription. The subscription's program added text of its own, which Lumogis can't show here. It could include the account's email address.";
