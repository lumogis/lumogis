// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085: the words about the home's standard AI model (Gemma 4 12B, or the small model on a
// computer that can't run it), and one pure function for the block on Settings → AI models.

import type { StandardModelId, StandardModelStatus } from "../api/adminOllama";

export type { StandardModelId, StandardModelStatus };

export const GEMMA_MODEL_ID: StandardModelId = "gemma-standard";
export const SMALL_MODEL_ID: StandardModelId = "llama";

export const SMALL_TITLE = "This Lumogis runs on a small AI model";
export const SMALL_TEXT =
  "Its answers will often be wrong, so check anything that matters. Speakers and multi-step tasks stay off.";
export const SEE_NEEDS_LINK = "See what this computer needs";
export const SETUP_QUESTION =
  "Does this computer have 32 GB of memory and an NVIDIA graphics card with at least 8 GB? Switch the card on for Lumogis first, then start it again.";
export const SETUP_GUIDE_LINK = "Graphics card guide";

export const SLOW_TITLE = "Gemma 4 12B needs more than this computer has now";
export const SLOW_TEXT = "Answers can be very slow or fail.";

export const OFFER_TEXT =
  "Gemma 4 12B gives much better answers and works with speakers. It is a 7.2 GB download and needs 32 GB of memory and an NVIDIA graphics card with at least 8 GB. We tested 12 GB; 8 GB is calculated.";
export const CAN_RUN_LINE = "This computer can run the standard model.";
export const OPERATOR_LINE =
  "The model list in .env (OLLAMA_EXTRA_MODELS) decides which models Lumogis downloads.";
export const DOWNLOAD_BUTTON = "Download";
export const USE_STANDARD_BUTTON = "Use as the standard model";
export const BACKGROUND_LINE = "Background work now uses Gemma 4 12B.";
export const AUTO_TOO_LINE = "So do Auto and speakers.";
export const stillDefaultLine = (name: string): string =>
  `New chats, Auto and speakers still use ${name}, because it is this household's default model.`;
export const THERE_TOO_BUTTON = "Use Gemma 4 12B there too";
export const BACK_TEXT =
  "Use the small model instead. Its answers will often be wrong, and speakers and multi-step tasks stay off.";
export const USE_SMALL_BUTTON = "Use the small model";
export const SMALL_SIZE_LINE = "2 GB download";

export const IS_STANDARD_LINE = "This is the standard model. To remove it, choose the other one first.";

export const NOT_INSTALLED_ERROR = "That model isn't downloaded yet. Download it first.";
export const UNREACHABLE_ERROR = "Lumogis can't reach its local AI right now. Try again in a minute.";

const GIB = 2 ** 30;

/** Why this computer does not pass the check now; `null` when it does. */
export function checkReasonLine(
  reason: StandardModelStatus["check_reason"],
  memoryBytes: number | null | undefined,
): string | null {
  switch (reason) {
    case "memory": {
      const need = "The standard model needs 32 GB of memory.";
      return memoryBytes ? `${need} Lumogis can use ${Math.round(memoryBytes / GIB)} GB here.` : need;
    }
    case "no_card":
      return "The standard model needs an NVIDIA graphics card with at least 8 GB (12 GB is better), switched on for Lumogis.";
    case "ollama_elsewhere":
      return "Ollama runs outside Lumogis, so Lumogis can't check that computer.";
    default:
      return null;
  }
}

export interface StandardModelView {
  /** The standard is Gemma: the block offers the way back, not the offer. */
  isGemma: boolean;
  currentLine: string;
  /** The line that stays on the page after the notice was dismissed. */
  showSmallLine: boolean;
  /** Shown above the offer: the computer check in words, and who decides the downloads. */
  checkLines: string[];
  /** Gemma on a computer that no longer has what it needs. */
  slowLines: string[];
  cardLine: string | null;
  /** The model the block can switch to, and whether Ollama has it (`null`: no answer). */
  target: StandardModelId;
  targetInstalled: boolean | null;
  /** Another household default still decides for chats, Auto and speakers. */
  chatDefault: string | null;
}

export function describeStandardModel(s: StandardModelStatus): StandardModelView {
  const isGemma = s.model_id === GEMMA_MODEL_ID;
  const reason = checkReasonLine(s.check_reason, s.memory_bytes);
  const checkLines: string[] = [];
  if (!isGemma) {
    checkLines.push(reason ?? CAN_RUN_LINE);
    if (s.source === "operator") checkLines.push(OPERATOR_LINE);
  }
  return {
    isGemma,
    currentLine: `The standard model is ${s.label}.`,
    showSmallLine: s.notice === "small",
    checkLines,
    slowLines: s.notice === "slow" ? [SLOW_TITLE, ...(reason ? [reason] : []), SLOW_TEXT] : [],
    cardLine:
      s.card_too_small && s.on_card_bytes != null
        ? `Only ${(s.on_card_bytes / GIB).toFixed(1)} GB of the model fit on the graphics card, so answers are slow. It needs a card with at least 8 GB.`
        : null,
    target: isGemma ? SMALL_MODEL_ID : GEMMA_MODEL_ID,
    targetInstalled: (isGemma ? s.small_installed : s.gemma_installed) ?? null,
    chatDefault: isGemma ? (s.chat_default_label ?? null) : null,
  };
}
