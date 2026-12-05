// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// `POST /api/v1/chat/followups` (LUM-1041): up to three follow-up questions for the
// latest answer, made by the model that wrote it. Core answers 200 with an empty list
// on every model-side failure; this function does not catch, the hook decides.

import type { ApiClient } from "./client";
import type { components } from "./generated/openapi";

export type ChatFollowUpsBody = components["schemas"]["ChatFollowUpsRequest"];
export type ChatFollowUpsResult = components["schemas"]["ChatFollowUpsResponse"];

/** The request model's caps (`ChatFollowUpsRequest`). Core truncates further. */
export const FOLLOWUP_QUESTION_MAX = 8_000;
export const FOLLOWUP_ANSWER_MAX = 32_000;
const MAX_SUGGESTIONS = 3;

export async function postChatFollowUps(
  client: ApiClient,
  body: ChatFollowUpsBody,
  signal: AbortSignal,
): Promise<string[]> {
  // Clip first: a long (or continued) answer over the cap would otherwise get a 422 and
  // never have suggestions. UTF-16 units, so never more code points than Core counts.
  const clipped: ChatFollowUpsBody = {
    model: body.model,
    question: body.question.slice(0, FOLLOWUP_QUESTION_MAX),
    answer: body.answer.slice(0, FOLLOWUP_ANSWER_MAX),
  };
  const res = await client.postJson<ChatFollowUpsBody, ChatFollowUpsResult>(
    "/api/v1/chat/followups",
    clipped,
    { signal },
  );
  // `skipped` is dropped on purpose: the UI never explains an empty result.
  const items = Array.isArray(res?.suggestions) ? res.suggestions : [];
  return items.filter((s): s is string => typeof s === "string").slice(0, MAX_SUGGESTIONS);
}
