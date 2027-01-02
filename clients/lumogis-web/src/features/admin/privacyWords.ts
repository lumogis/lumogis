// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import type { InstancePrivacyMode } from "../../api/privacyMode";

/** The level in words a household member reads (never the raw `local_only` / `allow_cloud`). */
export function privacyWords(policy: string): string {
  if (policy === "allow_cloud") return "Online AI allowed";
  if (policy === "allow_cleaned") return "Online AI, cleaned";
  if (policy === "allow_lookups") return "Local AI + online lookups";
  return "Local only";
}

/** What an online model receives when one is allowed (LUM-1017 added the files and photos). */
export const ONLINE_MODEL_RECEIVES =
  "An online model receives your question, the chat so far, and files and photos attached in a chat, including earlier ones in that chat.";

export interface PrivacyLevel {
  value: InstancePrivacyMode;
  label: string;
  description: string;
}

/** The four levels, strictest first; Core says which can be chosen. Shared by the household and the member panels. */
export const PRIVACY_LEVELS: PrivacyLevel[] = [
  {
    value: "local_only",
    label: "Local only",
    description: "Nothing you ask leaves this computer.",
  },
  {
    value: "allow_lookups",
    label: "Local AI + online lookups",
    description:
      "The AI runs here. Online lookups are allowed too, such as web search when an admin turns it on, price checks you ask for in chat, and reading the pages behind links saved in notes.",
  },
  {
    value: "allow_cleaned",
    label: "Online AI, cleaned",
    description:
      "A question can go to an online AI service only after Lumogis has hidden the names and numbers it finds in it and the person asking has read and approved the text. Photos and whole files stay here, and so does everything Lumogis does by itself.",
  },
  {
    value: "allow_cloud",
    label: "Online AI allowed",
    description: `Questions can also go to online AI services that are set up. ${ONLINE_MODEL_RECEIVES}`,
  },
];

/** The levels a household has when Core names none (a Core from before the cleaned level). */
export const DEFAULT_PRIVACY_CHOICES: InstancePrivacyMode[] = ["local_only", "allow_lookups", "allow_cloud"];

/** What the levels leave out; one line under both panels. */
export const PRIVACY_NOT_COVERED =
  "Privacy levels do not cover connections an admin sets up (mailbox, Paperless, feeds, phone notifications, backup, remote access), the update check, model downloads and the home address, or what Lumogis may do on its own (see What Lumogis may do).";

/** Shown to a member when the household level leaves them nothing to choose. */
export const LOCAL_ONLY_SENTENCE =
  "Your household's privacy level is Local only, so nothing you ask leaves this computer.";
