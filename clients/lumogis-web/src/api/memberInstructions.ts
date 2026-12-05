// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A member's personal instructions (LUM-1018): "About you" and "How Lumogis should
// answer", added by Core to every Lumogis Web chat for that member only.

import type { ApiClient } from "./client";

export interface MemberInstructions {
  about_you: string;
  answer_style: string;
  enabled: boolean;
  /** On and at least one box has text. */
  active: boolean;
  limits: { about_you: number; answer_style: number };
  /** `null` until the first save. */
  updated_at: string | null;
}

export interface MemberInstructionsBody {
  about_you: string;
  answer_style: string;
  enabled: boolean;
}

/** One query key for the page and the chat hint, so a save updates both. */
export const MEMBER_INSTRUCTIONS_QUERY_KEY = ["me", "instructions"] as const;

export async function fetchMemberInstructions(client: ApiClient): Promise<MemberInstructions> {
  return client.getJson<MemberInstructions>("/api/v1/me/instructions");
}

export async function putMemberInstructions(
  client: ApiClient,
  body: MemberInstructionsBody,
): Promise<MemberInstructions> {
  return client.putJson<MemberInstructionsBody, MemberInstructions>("/api/v1/me/instructions", body);
}

/** Characters as the server counts them (code points), not UTF-16 units: 1,000 emoji fit. */
export function charCount(text: string): number {
  return [...text].length;
}
