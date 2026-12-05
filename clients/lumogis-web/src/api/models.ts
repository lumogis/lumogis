// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Hand-written types for `GET /api/v1/models` (parent plan §API routes l. 708).
// Pinned against `orchestrator/models/api_v1.py::ModelDescriptor` and the
// enumeration in `orchestrator/routes/api_v1/chat.py::list_models`.

import type { ApiClient } from "./client";

/**
 * Why a model is off (LUM-881). Mirrors `ModelDisabledReason` in
 * `orchestrator/models/api_v1.py`; `tests/api/modelsContract.test.ts` ties it
 * to `openapi.snapshot.json`. Treat any other value like an omitted field.
 */
export const MODEL_DISABLED_REASONS = ["privacy_mode", "optional_disabled", "no_credentials"] as const;
export type ModelDisabledReason = (typeof MODEL_DISABLED_REASONS)[number];

export interface ModelDescriptor {
  id: string;
  label: string;
  is_local: boolean;
  enabled: boolean;
  provider: string;
  /**
   * LUM-1017: this model can look at photos itself. Core's one capability signal; a model
   * that cannot gets the text read from a photo instead. Read it, never probe.
   */
  accepts_images: boolean;
  /** `null` iff enabled. Optional: older servers and test mocks omit it. */
  disabled_reason?: ModelDisabledReason | null;
}

export interface ModelsResponse {
  models: ModelDescriptor[];
  /**
   * LUM-1061: the household default model for new chats (a configured model, not
   * necessarily enabled for this person). `null` when none is stored; optional:
   * older servers and test mocks omit it. Apply it with `pickStartModel`.
   */
  default_model_id?: string | null;
}

/** React Query key for `GET /api/v1/models` (shared with `AnswerRatingsCard`). */
export const MODELS_QUERY_KEY = ["models"] as const;

export interface HouseholdDefaultModelResponse {
  default_model_id: string;
}

/** Admin: set the model every new chat in the household starts with (LUM-1061). */
export function setHouseholdDefaultModel(
  client: ApiClient,
  modelId: string,
): Promise<HouseholdDefaultModelResponse> {
  return client.putJson<{ model_id: string }, HouseholdDefaultModelResponse>(
    "/api/v1/admin/models/default",
    { model_id: modelId },
  );
}
