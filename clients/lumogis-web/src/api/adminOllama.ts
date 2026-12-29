// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Typed admin Ollama routes: /api/v1/admin/ollama/* (LUM-451).

import type { ApiClient } from "./client";
import type { components } from "./generated/openapi";

/** LUM-1085: the home's standard local model and what this computer can run. */
export type StandardModelStatus = components["schemas"]["StandardModelStatus"];
export type StandardModelId = NonNullable<components["schemas"]["StandardModelRequest"]["model_id"]>;

/** Whether a model fits this computer's memory (LUM-1061, `model_fit` on the server). */
export type ModelFit = "fits" | "tight" | "too_big";

// Optional (`?`), not `| null`: the discovery route drops `None` (`response_model_exclude_none`).
export interface OllamaLocalModel {
  name: string;
  size?: number;
  display_name?: string;
  modified_at?: string;
  details?: { parameter_size?: string };
  memory_needed_bytes?: number;
  fit?: ModelFit;
}

/** One row of the "Add a model" list (LUM-1061). */
export interface OllamaSuggestedModel {
  name: string;
  display_name: string;
  description: string;
  size_bytes: number;
  memory_needed_bytes: number;
  fit?: ModelFit;
  installed: boolean;
}

export interface OllamaCatalogEntry {
  name: string;
  installed: boolean;
  display_name: string;
  description?: string;
  tags?: string[];
}

export interface OllamaDiscoveryResponse {
  local: OllamaLocalModel[];
  catalog: OllamaCatalogEntry[];
  alias_map: Record<string, string>;
  embedding_model: string;
  default_model?: string | null;
  machine_memory_bytes?: number;
  suggestions?: OllamaSuggestedModel[];
  /** Optional here: older servers and test mocks omit it. */
  standard?: StandardModelStatus;
}

export interface OllamaDeleteResponse {
  status: string;
  name: string;
}

export type OllamaPullJobStatus = "pending" | "running" | "succeeded" | "failed";

export interface OllamaPullJob {
  job_id: string;
  model_name: string;
  status: OllamaPullJobStatus;
  progress_pct: number | null;
  status_message: string | null;
  error_message: string | null;
  qdrant_init_warning: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface OllamaPullStartResponse {
  status: string;
  job_id: string;
}

export interface OllamaPullActiveResponse {
  job: OllamaPullJob | null;
}

export function fetchOllamaDiscovery(client: ApiClient): Promise<OllamaDiscoveryResponse> {
  return client.getJson<OllamaDiscoveryResponse>("/api/v1/admin/ollama/discovery");
}

export function startOllamaPull(client: ApiClient, name: string): Promise<OllamaPullStartResponse> {
  return client.postJson<{ name: string }, OllamaPullStartResponse>(
    "/api/v1/admin/ollama/pull/async",
    { name },
  );
}

export function fetchOllamaPullJob(client: ApiClient, jobId: string): Promise<OllamaPullJob> {
  return client.getJson<OllamaPullJob>(
    `/api/v1/admin/ollama/pull/jobs/${encodeURIComponent(jobId)}`,
  );
}

export function fetchActiveOllamaPullJob(client: ApiClient): Promise<OllamaPullActiveResponse> {
  return client.getJson<OllamaPullActiveResponse>("/api/v1/admin/ollama/pull/jobs/active");
}

export function deleteOllamaModel(client: ApiClient, name: string): Promise<OllamaDeleteResponse> {
  return client.postJson<{ name: string }, OllamaDeleteResponse>(
    "/api/v1/admin/ollama/delete",
    { name },
  );
}

/** `null`: stop using the standard model. */
export function setStandardModel(client: ApiClient, modelId: StandardModelId | null): Promise<StandardModelStatus> {
  return client.putJson<{ model_id: StandardModelId | null }, StandardModelStatus>(
    "/api/v1/admin/ollama/standard",
    { model_id: modelId },
  );
}
