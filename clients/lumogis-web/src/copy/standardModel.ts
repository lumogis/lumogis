// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085: the words about the home's standard AI model (Gemma 4 12B, or none), and one pure
// function for the block on Settings → AI models.

import type { StandardModelId, StandardModelStatus } from "../api/adminOllama";

export type { StandardModelId, StandardModelStatus };

export const GEMMA_MODEL_ID: StandardModelId = "gemma-standard";

export const NO_MODEL_TITLE = "No AI model yet";
export const NO_MODEL_ADMIN_TEXT =
  "Chat has nothing to answer with. Set up the standard model, or add an online AI key. A key alone isn't enough: online AI must also be allowed in Settings → Privacy.";
export const NO_MODEL_MEMBER_TEXT = "Ask the person who looks after Lumogis to set one up.";
export const AI_MODELS_LINK = "Settings → AI models";
export const PRIVACY_LINK = "Settings → Privacy";
export const SEE_NEEDS_LINK = "See what this computer needs";
export const SETUP_ONLINE_LINE =
  "Or create your account, add an online AI key under Settings → AI models and allow online AI under Settings → Privacy. Nothing goes online until you do.";
export const SETUP_OPERATOR_LINE =
  "The model list in .env (OLLAMA_EXTRA_MODELS) does not name the standard model.";
export const SETUP_GUIDE_LINK = "Graphics card guide";
/** For a settings page whose work needs a model on this computer. */
export const NO_LOCAL_MODEL_LINE =
  "This needs an AI model on this computer, and there is none yet. An admin can set one up in Settings → AI models.";

export const SLOW_TITLE = "Gemma 4 12B needs more than this computer has now";
export const SLOW_TEXT = "Answers can be very slow or fail.";

export const OFFER_TEXT =
  "Gemma 4 12B answers chat on this computer and works with speakers. It is a 7.2 GB download and needs 32 GB of memory and an NVIDIA graphics card with at least 8 GB. We tested 12 GB; 8 GB is calculated.";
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
export const NO_STANDARD_LINE = "This home has no standard model.";
export const chatUsesLine = (name: string): string => `Chat uses ${name}.`;
export const NEEDS_STANDARD = [
  "Sorting and drafting email",
  "Names in documents",
  "Chat summaries",
  // Typed reminders and list commands work without a model.
  '"Do it for me": reminders, lists and notes prepared from a text or a loose sentence, and home automations',
  "Deep research",
  "Web search words",
  "Calendar summaries",
  "The weekly review",
  "Speakers",
] as const;
export const OFF_WITHOUT_LINE = "Off until this home has one:";
export const MAYBE_OFF_LINE = "Some of these may be off until this home has one:";
export const STOP_TEXT = "If you stop using it, these can switch off:";
export const STOP_BUTTON = "Stop using Gemma 4 12B";
export const STOP_TITLE = "Stop using Gemma 4 12B?";
export const STOP_CONFIRM =
  "Lumogis stops using it for chat and background work. The download stays on this computer until you remove it. If no other model runs here, Auto then answers online for everyone whose privacy level allows it. Passages from your documents and your saved facts can go with a question; emails, photos and memories stay here.";

export const IS_STANDARD_LINE = "This is the standard model. To remove it, stop using it as the standard model first.";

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
  /** The standard is Gemma: the block offers to stop using it, not the offer. */
  isGemma: boolean;
  currentLine: string;
  /** Without a standard: the local model chat uses instead. */
  chatLocalLine: string | null;
  /** Shown above the offer: the computer check in words, and who decides the downloads. */
  checkLines: string[];
  /** Gemma on a computer that no longer has what it needs. */
  slowLines: string[];
  cardLine: string | null;
  /** Whether Ollama has Gemma (`null`: no answer). */
  gemmaInstalled: boolean | null;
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
    currentLine: isGemma ? `The standard model is ${s.label}.` : NO_STANDARD_LINE,
    chatLocalLine: !isGemma && s.chat_local_label ? chatUsesLine(s.chat_local_label) : null,
    checkLines,
    slowLines: s.notice === "slow" ? [SLOW_TITLE, ...(reason ? [reason] : []), SLOW_TEXT] : [],
    cardLine:
      s.card_too_small && s.on_card_bytes != null
        ? `Only ${(s.on_card_bytes / GIB).toFixed(1)} GB of the model fit on the graphics card, so answers are slow. It needs a card with at least 8 GB.`
        : null,
    gemmaInstalled: s.gemma_installed ?? null,
    chatDefault: isGemma ? (s.chat_default_label ?? null) : null,
  };
}
