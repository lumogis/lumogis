// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-881 — the exact sentence and link that explain why online models are off
// because of the privacy level (ADR 147, LUM-1092). Pure: no React, no fetching. The
// show-condition is `catalogHasPrivacyBlock`, shared by every surface.

import type { ModelDescriptor } from "../../api/models";
import type { MePrivacyModeResponse } from "../../api/privacyMode";
import { privacyWords } from "../admin/privacyWords";

export type PrivacyHintSurface = "picker" | "key-save";

export interface PrivacyHintCopy {
  text: string;
  linkTo: string | null;
  linkLabel: string | null;
}

// LUM-1092: the level is set on Settings → Privacy, for admins and for members.
export const ADMIN_PRIVACY_PATH = "/settings/privacy";
export const ME_PRIVACY_PATH = "/settings/privacy";
/** An admin who follows this link wants online AI: the page selects the cleaned level (LUM-1125). */
export const TURN_ONLINE_AI_ON_PARAM = "online-ai";
export const ADMIN_TURN_ONLINE_AI_ON_PATH = `${ADMIN_PRIVACY_PATH}?${TURN_ONLINE_AI_ON_PARAM}=on`;

/** True when the caller's model list contains a model blocked by the privacy level. */
export function catalogHasPrivacyBlock(models: readonly ModelDescriptor[]): boolean {
  return models.some((m) => m.disabled_reason === "privacy_mode");
}

const ASK_ADMIN = "Ask your household admin if you need them.";

function adminLink(label: string): Pick<PrivacyHintCopy, "linkTo" | "linkLabel"> {
  return { linkTo: ADMIN_TURN_ONLINE_AI_ON_PATH, linkLabel: label };
}

const NO_LINK = { linkTo: null, linkLabel: null } as const;

/**
 * Pick the privacy-block copy, or `null` when nothing should be said.
 * Rows are evaluated top to bottom; the first match wins (plan LUM-881,
 * "Copy"). Whether to render at all is decided by the caller with
 * `catalogHasPrivacyBlock`.
 */
export function privacyBlockCopy(args: {
  me: MePrivacyModeResponse | null;
  isAdmin: boolean;
  surface: PrivacyHintSurface;
  adminTier?: boolean;
}): PrivacyHintCopy | null {
  const { me, isAdmin, surface, adminTier = false } = args;
  const picker = surface === "picker";

  // Row 1 — online AI is allowed: nothing to explain.
  if (me !== null && me.privacy_effective === "allow_cloud") return null;

  // Row 2 — the policy fetch failed. The picker still explains; key-save does
  // not claim a block it could not confirm.
  if (me === null) {
    if (!picker) return null;
    return isAdmin
      ? {
          text: "Online models are off because of the privacy level.",
          ...adminLink("Privacy level settings"),
        }
      : {
          text: `Online models are off because of the privacy level. ${ASK_ADMIN}`,
          ...NO_LINK,
        };
  }

  // Row 3 — the household's level is below Online AI allowed.
  if (me.instance.privacy_effective !== "allow_cloud") {
    const words = privacyWords(me.instance.privacy_effective);
    if (isAdmin) {
      return {
        text: picker
          ? `Online models are off because the household privacy level is ${words}.`
          : `Online models stay off while the household privacy level is ${words}.`,
        ...adminLink("Change the privacy level"),
      };
    }
    return {
      text: picker
        ? `Online models are off because your household's privacy level is ${words}. ${ASK_ADMIN}`
        : `Online models stay off while your household's privacy level is ${words}. ${ASK_ADMIN}`,
      ...NO_LINK,
    };
  }

  // Row 4 — the household allows online AI; this member chose a stricter level.
  // The admin's own choice says nothing about the tier being edited.
  // Known gap (older than LUM-1092): Settings → Privacy shows admins the household
  // panel only, so an admin's own stricter choice has no control there yet.
  if (!picker && adminTier) return null;
  return {
    text: picker
      ? "Online models are off because you chose a stricter privacy level for yourself."
      : "Online models stay off for you because you chose a stricter privacy level for yourself.",
    linkTo: ME_PRIVACY_PATH,
    linkLabel: "Change your privacy level",
  };
}
