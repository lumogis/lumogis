// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Admin counts of chat-answer ratings per model (LUM-1047). Counts only: Core returns model
// ids, never member ids, message text or chat ids; the card resolves friendly names itself.

import type { ApiClient } from "./client";

export interface AnswerRatingCount {
  /** `web_messages.model`; null for answers saved without a model. */
  model: string | null;
  up: number;
  down: number;
}

export async function getAnswerRatings(client: ApiClient): Promise<{ models: AnswerRatingCount[] }> {
  return client.getJson<{ models: AnswerRatingCount[] }>("/api/v1/admin/answer-ratings");
}
