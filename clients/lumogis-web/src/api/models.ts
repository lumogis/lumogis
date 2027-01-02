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
  /**
   * LUM-1047: reached through a subscription plan (`models.yaml` `subscription: true`); the chat
   * picker groups it under "Subscription", and the cleaned path says that the subscription's program
   * adds text of its own. It never changes availability. Optional: older servers and mocks omit it.
   */
  subscription?: boolean;
  /** A downloaded copy of the former small model: a person may pick it, the page never does. */
  retired?: boolean;
}

export interface ModelsResponse {
  models: ModelDescriptor[];
  /**
   * LUM-1061: the household default model for new chats (a configured model, not
   * necessarily enabled for this person). `null` when none is stored; optional:
   * older servers and test mocks omit it. Apply it with `pickStartModel`.
   */
  default_model_id?: string | null;
  /**
   * LUM-878: "Ask online" can be offered under a local Auto answer (cloud allowed for this
   * person and an online model usable). Optional: older servers and test mocks omit it.
   */
  auto_can_go_online?: boolean;
  /**
   * LUM-1127: online models this person can ask with names and numbers hidden, after reading the
   * text. Optional: older servers and test mocks omit it.
   */
  cleaned_models?: string[];
  /** Auto works, but only online: this home has no local model. */
  auto_online_only?: boolean;
  /**
   * "none": this person has no chat model at all. "slow" (admins only): this computer no
   * longer has what the standard model needs.
   */
  model_notice?: "none" | "slow" | null;
}

/** LUM-878: the id of chat "Auto" (Core picks the path and the model per question). */
export const AUTO_MODEL_ID = "auto";

/** LUM-878: the "Auto" descriptor (`provider: "lumogis"`); it is never a local or online model. */
export function isAutoModel(m: Pick<ModelDescriptor, "id" | "provider">): boolean {
  return m.provider === "lumogis" && m.id === AUTO_MODEL_ID;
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
